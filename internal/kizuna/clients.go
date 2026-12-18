package kizuna

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/palmaguer/kizuna-router/internal/avalanche"
	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/kizuna/mcp"
)

var clients = []string{"opencode", "codex", "claude", "pi"}

const codexCatalogSHA = "46a084eb29fd60c0c70794695f30cf0a427f02622e5c5888001bd010de64d8cb"

func jsonBytes(v any) ([]byte, error) {
	var b bytes.Buffer
	err := writeJSON(&b, v)
	return b.Bytes(), err
}

func clientURL(value, path string, ipv4 bool) (string, error) {
	u, err := url.Parse(value)
	if err != nil || u.Path != path || u.RawPath != "" || u.Port() == "" {
		return "", errors.New("use an explicit loopback HTTP port and the expected API path")
	}
	port, err := strconv.ParseUint(u.Port(), 10, 16)
	if err != nil || port == 11434 {
		return "", errors.New("expected an explicit non-Ollama loopback port")
	}
	if ip := net.ParseIP(u.Hostname()); ipv4 && (ip == nil || ip.To4() == nil || strings.Contains(u.Hostname(), ":")) {
		return "", errors.New("client requires a numeric IPv4 loopback URL")
	}
	u.Path = ""
	origin, err := localOrigin(u.String())
	if err != nil {
		return "", err
	}
	return origin + path, nil
}

func piModels(endpoint string, s settings) object {
	models := []any{}
	for _, name := range keys(s.Models) {
		m := s.Models[name]
		models = append(models, object{"id": m.Tag, "input": []string{"text"}, "reasoning": false, "contextWindow": m.Context,
			"maxTokens": max(1, min(2048, m.Context/4))})
	}
	return object{"providers": object{"kizuna": object{"baseUrl": endpoint, "apiKey": "local", "api": "openai-completions",
		"compat": object{"supportsStore": false, "supportsDeveloperRole": false, "supportsReasoningEffort": false,
			"supportsStrictMode": false, "maxTokensField": "max_completion_tokens"}, "models": models}}}
}

var avalancheConfig = avalanche.Config

var avalancheAgents = map[string]string{
	"coordinator": "barret",
	"architect":   "red-xiii",
	"developer":   "cloud",
	"qa":          "tifa",
	"docs":        "aerith",
}

func openCodeConfig(endpoint string, s settings) (object, error) {
	config, err := decodeObject(avalancheConfig)
	if err != nil {
		return nil, fmt.Errorf("invalid embedded Avalanche configuration: %w", err)
	}
	models := object{}
	for _, m := range s.Models {
		models[m.Tag] = object{"name": m.Tag, "limit": object{"context": m.Context, "output": max(1, min(4096, m.Context/4))}}
	}
	agents := obj(config["agents"])
	for _, role := range roles {
		agent := obj(agents[avalancheAgents[role]])
		if agent == nil {
			return nil, fmt.Errorf("missing Avalanche profile for %s", role)
		}
		agent["model"] = "kizuna/" + s.Models[s.Roles[role]].Tag
	}
	for _, id := range []string{"general", "explore"} {
		agents[id] = object{"disabled": true}
	}
	config["autoupdate"] = false
	config["enabled_providers"] = []string{"kizuna"}
	config["provider"] = object{"kizuna": object{
		"npm": "@ai-sdk/openai-compatible", "name": "Kizuna guarded gateway",
		"options": object{"baseURL": endpoint, "apiKey": "local-no-secret"}, "models": models,
	}}
	config["model"] = obj(agents[str(config["default_agent"])])["model"]
	return config, nil
}

func claudeConfig(endpoint string, s settings) object {
	agents := object{}
	context := s.Models[s.Roles["coordinator"]].Context
	for _, role := range roles[1:] {
		prompt, tools := "Inspect and report; do not edit files or execute commands.", []string{"Read"}
		if role == "developer" {
			prompt, tools = "Implement only authorized changes; request approval. Preserve unrelated changes.", []string{"Read", "Edit"}
		}
		m := s.Models[s.Roles[role]]
		agents[role] = object{"description": "Kizuna " + role, "prompt": prompt, "model": m.Tag, "tools": tools}
		context = min(context, m.Context)
	}
	return object{"bridge": endpoint, "model": s.Models[s.Roles["coordinator"]].Tag, "agents": agents, "context": context}
}

func tomlString(s string) string {
	var b bytes.Buffer
	enc := json.NewEncoder(&b)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(s)
	return strings.TrimSuffix(b.String(), "\n")
}

func codexFiles(dir, endpoint string, s settings, template object) (map[string][]byte, error) {
	var source object
	for _, v := range arr(template["models"]) {
		row := obj(v)
		if row == nil {
			return nil, errors.New("invalid Codex model catalog")
		}
		if row["slug"] == "gpt-5.5" {
			if source != nil {
				return nil, errors.New("catalog must contain exactly one gpt-5.5 template")
			}
			source = row
		}
	}
	if source == nil {
		return nil, errors.New("catalog must contain exactly one gpt-5.5 template")
	}
	catalog := []any{}
	for _, name := range keys(s.Models) {
		m := s.Models[name]
		item := maps.Clone(source)
		maps.Copy(item, object{"slug": m.Tag, "display_name": m.Tag, "description": "Local model; capabilities unverified",
			"context_window": m.Context, "max_context_window": m.Context, "auto_compact_token_limit": nil, "input_modalities": []string{"text"},
			"truncation_policy": object{"mode": "tokens", "limit": max(1, min(10000, m.Context/2))}, "prefer_websockets": false,
			"supports_image_detail_original": false, "supports_parallel_tool_calls": false, "support_verbosity": false,
			"supports_reasoning_effort_updates": false, "supports_reasoning_summaries": false, "supports_reasoning_summary_parameter": false,
			"upgrade": nil, "web_search_tool_type": "text", "supports_search_tool": false, "service_tiers": []any{},
			"additional_speed_tiers": []any{}, "default_service_tier": nil, "default_reasoning_level": nil,
			"supported_reasoning_levels": []any{}, "apply_patch_tool_type": "freeform"})
		catalog = append(catalog, item)
	}
	dir, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return nil, err
	}
	lines := []string{"model = " + tomlString(s.Models[s.Roles["coordinator"]].Tag),
		"model_provider = \"kizuna\"", "model_catalog_json = " + tomlString(filepath.Join(dir, "catalog.json")),
		"approval_policy = \"on-request\"", "sandbox_mode = \"read-only\"", "web_search = \"disabled\"",
		"[model_providers.kizuna]", "name = \"Kizuna local Responses bridge\"", "base_url = " + tomlString(endpoint),
		"wire_api = \"responses\"", "requires_openai_auth = false", "[features]", "multi_agent = true", "tool_search = false"}
	files := map[string][]byte{}
	for _, role := range roles[1:] {
		lines = append(lines, "[agents."+role+"]", "description = "+tomlString("Kizuna "+role), "config_file = "+tomlString(role+".toml"))
		prompt := "Inspect and report; do not modify files or execute commands."
		if role == "developer" {
			prompt = codexDeveloperInstructions
		}
		files[role+".toml"] = []byte("model = " + tomlString(s.Models[s.Roles[role]].Tag) +
			"\nsandbox_mode = \"read-only\"\ndeveloper_instructions = " + tomlString("Act as "+role+". "+prompt) + "\n")
	}
	files["config.toml"] = []byte(strings.Join(lines, "\n") + "\n")
	files["catalog.json"], err = jsonBytes(object{"models": catalog})
	return files, err
}

func jsonFiles(contents object) (map[string][]byte, error) {
	files := make(map[string][]byte, len(contents))
	for name, value := range contents {
		raw, err := jsonBytes(value)
		if err != nil {
			return nil, err
		}
		files[name] = raw
	}
	return files, nil
}

func absent(dir string, names []string) error {
	for _, name := range names {
		_, err := os.Lstat(filepath.Join(dir, name))
		if err == nil {
			return fmt.Errorf("configuration collision: %s", name)
		}
		if !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	return nil
}

func writeExclusive(path string, body []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(body)
	return errors.Join(err, f.Close())
}

func publishFiles(dir string, files map[string][]byte, receipt string) error {
	order := keys(files)
	if receipt != "" {
		order = slices.DeleteFunc(order, func(s string) bool { return s == receipt })
		order = append(order, receipt)
	}
	for i, name := range order {
		if err := writeExclusive(filepath.Join(dir, name), files[name]); err != nil {
			for j := i - 1; j >= 0; j-- {
				old := filepath.Join(dir, order[j])
				if raw, err := readRegular(old, maxReply); err == nil && bytes.Equal(raw, files[order[j]]) {
					_ = os.Remove(old)
				}
			}
			return err
		}
	}
	return nil
}

func receiptName(client string) string {
	if client == "claude" {
		return "receipt.json"
	}
	return ".kizuna-" + client + "-receipt.json"
}

func addReceipt(client string, files map[string][]byte) error {
	data := object{}
	switch client {
	case "claude":
		data = object{"version": 1, "sha256": digest(files["adapter.json"])}
	case "opencode":
		data = object{"sha256": digest(files["opencode.json"])}
	default:
		for name, raw := range files {
			data[name] = digest(raw)
		}
	}
	raw, err := json.Marshal(data)
	if err != nil {
		return err
	}
	files[receiptName(client)] = append(raw, '\n')
	return nil
}

func installedFiles(client, dir string) (map[string][]byte, error) {
	name := receiptName(client)
	raw, err := readRegular(filepath.Join(dir, name), maxInput)
	if err != nil {
		return nil, err
	}
	doc, err := decodeObject(raw)
	if err != nil {
		return nil, err
	}
	var expected []string
	switch client {
	case "pi":
		expected = []string{"models.json", "settings.json"}
	case "codex":
		expected = []string{"config.toml", "catalog.json", "architect.toml", "developer.toml", "qa.toml", "docs.toml"}
	case "opencode":
		if len(doc) != 1 {
			return nil, errors.New("invalid OpenCode receipt")
		}
		doc, expected = object{"opencode.json": doc["sha256"]}, []string{"opencode.json"}
	case "claude":
		version, _ := integer(doc["version"])
		if len(doc) != 2 || version != 1 {
			return nil, errors.New("invalid Claude receipt")
		}
		doc, expected = object{"adapter.json": doc["sha256"]}, []string{"adapter.json"}
	}
	if len(doc) != len(expected) {
		return nil, errors.New("invalid ownership receipt")
	}
	files := map[string][]byte{name: raw}
	for _, name := range expected {
		content, err := readRegular(filepath.Join(dir, name), maxReply)
		if err != nil || digest(content) != doc[name] {
			return nil, fmt.Errorf("generated file missing or modified: %s", name)
		}
		files[name] = content
	}
	if client == "claude" {
		doc, err := decodeObject(files["adapter.json"])
		if err != nil {
			return nil, err
		}
		if _, err := clientURL(str(doc["bridge"]), "", true); err != nil {
			return nil, err
		}
	}
	return files, nil
}

func (c cli) installation(action string, args []string) error {
	if len(args) == 0 || args[0] == "-h" || args[0] == "--help" {
		fmt.Fprintf(c.out, "Usage: kizuna %s {%s} [options]\n", action, strings.Join(clients, ","))
		return nil
	}
	client := args[0]
	if !slices.Contains(clients, client) {
		return usageError("unsupported client: " + client)
	}
	f := c.flags(action+" "+client+" --destination DIR [options]", "Manage generated settings in an existing directory.")
	dir := f.String("destination", "", "Absolute integration directory")
	var gatewayURL, path, template, policy string
	var dry bool
	if action == "install" {
		option := "gateway"
		if client == "codex" || client == "claude" {
			option = "bridge"
		}
		f.StringVar(&gatewayURL, option, "", "Loopback HTTP URL")
		f.StringVar(&path, "config-file", "", configHelp)
		f.BoolVar(&dry, "dry-run", false, "Print generated settings without writing")
		if client == "codex" {
			f.StringVar(&template, "template-catalog", "", "Absolute path to the pinned Codex 0.177.4 catalog")
		}
		if client == "opencode" {
			f.StringVar(&policy, "mcp-policy", "", "Absolute path to an approved MCP policy for the destination workspace")
		}
	}
	if _, err := parseFlags(f, args[1:], 0); err != nil {
		return err
	}
	if err := privateDirectory(*dir); err != nil {
		return err
	}
	if action == "uninstall" {
		files, err := installedFiles(client, *dir)
		if err != nil {
			return err
		}
		names := keys(files)
		receipt := receiptName(client)
		names = slices.DeleteFunc(names, func(name string) bool { return name == receipt })
		for _, name := range append(names, receipt) {
			if err := os.Remove(filepath.Join(*dir, name)); err != nil {
				return err
			}
		}
		fmt.Fprintln(c.out, "Removed unchanged generated files")
		return nil
	}
	if client == "claude" || client == "codex" {
		if client == "claude" {
			resolved, err := filepath.EvalSymlinks(*dir)
			if err != nil {
				return err
			}
			home, _ := os.UserHomeDir()
			home, _ = filepath.EvalSymlinks(home)
			if resolved == home || filepath.Base(resolved) == ".claude" || filepath.Base(*dir) == ".claude" {
				return errors.New("destination must not be a Claude configuration directory")
			}
		}
		entries, err := os.ReadDir(*dir)
		if err != nil {
			return err
		}
		if len(entries) != 0 {
			return errors.New("destination must be empty")
		}
	}
	s, err := loadSettings(path)
	if err != nil {
		return err
	}
	if s.Routes != nil {
		return usageError("registered routes require an authenticated temporary agent session")
	}
	apiPath := "/v1"
	if client == "claude" {
		apiPath = ""
	}
	endpoint, err := clientURL(gatewayURL, apiPath, client != "pi")
	if err != nil {
		return err
	}
	var preview object
	var files map[string][]byte
	switch client {
	case "pi":
		preview = object{"models.json": piModels(endpoint, s),
			"settings.json": object{"defaultProvider": "kizuna", "defaultModel": s.Models[s.Roles["coordinator"]].Tag}}
		files, err = jsonFiles(preview)
	case "opencode":
		preview, err = openCodeConfig(endpoint, s)
		if err != nil {
			return err
		}
		if policy != "" {
			if err := mcp.ConfigureOpenCode(preview, *dir, policy, avalancheAgents); err != nil {
				return err
			}
		}
		files, err = jsonFiles(object{"opencode.json": preview})
		if check := absent(*dir, []string{"opencode.jsonc", ".opencode"}); check != nil {
			return check
		}
	case "claude":
		preview = claudeConfig(endpoint, s)
		files, err = jsonFiles(object{"adapter.json": preview})
	case "codex":
		if template == "" {
			return usageError("--template-catalog is required")
		}
		raw, err := readFile(template, maxReply)
		if err != nil {
			return err
		}
		if digest(raw) != codexCatalogSHA {
			return errors.New("template hash does not match Codex 0.177.4 catalog")
		}
		doc, err := decodeObject(raw)
		if err != nil {
			return err
		}
		files, err = codexFiles(*dir, endpoint, s, doc)
		if err != nil {
			return err
		}
		preview = object{}
		for name, raw := range files {
			preview[name] = string(raw)
		}
	}
	if err != nil {
		return err
	}
	if err := addReceipt(client, files); err != nil {
		return err
	}
	if err := absent(*dir, keys(files)); err != nil {
		return err
	}
	if dry {
		return writeJSON(c.out, preview)
	}
	if err := publishFiles(*dir, files, receiptName(client)); err != nil {
		return err
	}
	if client == "claude" {
		return writeJSON(c.out, preview)
	}
	fmt.Fprintf(c.out, "Installed %s configuration\n", client)
	return nil
}

func envMap() map[string]string {
	env := map[string]string{}
	for _, line := range os.Environ() {
		key, value, ok := strings.Cut(line, "=")
		if ok {
			env[key] = value
		}
	}
	delete(env, "LM_API_TOKEN")
	return env
}

func envList(env map[string]string) []string {
	out := make([]string, 0, len(env))
	for _, key := range keys(env) {
		out = append(out, key+"="+env[key])
	}
	return out
}

func (c cli) session(client string, args []string) (int, error) {
	f := c.flags(client+" [options]", "Launch "+client+" with a temporary loopback gateway and the configured coordinator. "+stateHelp)
	path := f.String("config-file", "", configHelp)
	var memoryFloor runtimeMemoryFloor
	memoryFloor.addFlag(f)
	if _, err := parseFlags(f, args, 0); err != nil {
		return 0, err
	}
	s, err := loadSettings(*path)
	if err != nil {
		return 0, err
	}
	if err := memoryFloor.apply(s); err != nil {
		return 0, err
	}
	executable, err := exec.LookPath(client)
	if err != nil {
		return 0, fmt.Errorf("%s executable not found in PATH", client)
	}
	executable, err = filepath.Abs(executable)
	if err != nil {
		return 0, err
	}
	dir, err := os.MkdirTemp("", "kizuna-"+client+"-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(dir)
	g := &gateway{controller: newController(s), wait: 2 * time.Second, maxWaiters: 32, unload: true, log: c.err}
	if s.Routes != nil {
		g.token = uid("kizuna-")
		g.confirm = c.sessionRouteConfirmation()
	}
	server, origin, _, err := startLocalServer(g, 0)
	if err != nil {
		return 0, err
	}
	defer server.Close()
	base := origin + "/v1"
	env := envMap()
	delete(env, "LM_API_TOKEN")
	for _, candidates := range s.Routes {
		for _, candidate := range candidates {
			delete(env, candidate.source.keyEnv)
		}
	}
	coordinator := s.Models[s.Roles["coordinator"]].Tag
	command := []string{executable}
	switch client {
	case "pi":
		models := piModels(base, s)
		if g.token != "" {
			obj(obj(models["providers"])["kizuna"])["apiKey"] = g.token
		}
		raw, err := jsonBytes(models)
		if err != nil {
			return 0, err
		}
		if err := writeExclusive(filepath.Join(dir, "models.json"), raw); err != nil {
			return 0, err
		}
		command = append(command, "--agent-dir", dir, "--offline", "--no-session", "--provider", "kizuna", "--model", coordinator)
	case "opencode":
		data, err := openCodeConfig(base, s)
		if err != nil {
			return 0, err
		}
		if g.token != "" {
			obj(obj(obj(data["provider"])["kizuna"])["options"])["apiKey"] = g.token
		}
		raw, err := jsonBytes(data)
		if err != nil {
			return 0, err
		}
		path := filepath.Join(dir, "opencode.json")
		if err := writeExclusive(path, raw); err != nil {
			return 0, err
		}
		maps.DeleteFunc(env, func(key, _ string) bool { return strings.HasPrefix(key, "OPENCODE_") })
		dataHome := env["XDG_DATA_HOME"]
		if !filepath.IsAbs(dataHome) {
			home, err := os.UserHomeDir()
			if err != nil {
				return 0, err
			}
			dataHome = filepath.Join(home, ".local", "share")
		}
		dataHome = filepath.Join(dataHome, "kizuna", "opencode")
		if err := os.MkdirAll(dataHome, 0700); err != nil {
			return 0, err
		}
		for _, name := range []string{"CONFIG", "CACHE", "STATE"} {
			env["XDG_"+name+"_HOME"] = filepath.Join(dir, strings.ToLower(name))
		}
		env["XDG_DATA_HOME"] = dataHome
		env["OPENCODE_CONFIG"] = path
		for _, name := range []string{"PROJECT_CONFIG", "MODELS_FETCH", "AUTOUPDATE", "CLAUDE_CODE"} {
			env["OPENCODE_DISABLE_"+name] = "true"
		}
		command = append(command, "--standalone")
	case "codex":
		maps.DeleteFunc(env, func(key, _ string) bool {
			return strings.HasPrefix(key, "CODEX_") || strings.HasPrefix(key, "OPENAI_") || strings.HasPrefix(key, "CHATGPT_")
		})
		env["CODEX_HOME"] = dir
		ctx, cancel := context.WithTimeout(c.ctx, 15*time.Second)
		probe := exec.CommandContext(ctx, executable, "debug", "models", "--bundled")
		probe.Dir, probe.Env = dir, envList(env)
		reader, err := probe.StdoutPipe()
		if err != nil {
			cancel()
			return 0, err
		}
		if err := probe.Start(); err != nil {
			cancel()
			return 0, err
		}
		raw, readErr := readLimited(reader, maxReply)
		reader.Close()
		err = probe.Wait()
		cancel()
		if readErr != nil || err != nil {
			return 0, fmt.Errorf("this Codex session requires a CLI with codex debug models --bundled: %w", errors.Join(readErr, err))
		}
		catalog, err := decodeObject(raw)
		if err != nil {
			return 0, err
		}
		forward := newBridge("responses", base, false)
		forward.token = g.token
		bridge, bridgeOrigin, _, err := startLocalServer(forward, 0)
		if err != nil {
			return 0, err
		}
		defer bridge.Close()
		files, err := codexFiles(dir, bridgeOrigin+"/v1", s, catalog)
		if err != nil {
			return 0, err
		}
		if g.token != "" {
			const envName = "KIZUNA_SESSION_TOKEN"
			env[envName] = g.token
			files["config.toml"] = bytes.Replace(files["config.toml"], []byte("requires_openai_auth = false"),
				[]byte("requires_openai_auth = false\nenv_key = "+tomlString(envName)), 1)
		}
		if err := publishFiles(dir, files, ""); err != nil {
			return 0, err
		}
		command = append(command, "--no-daemon", "--disable", "plugins", "--model", coordinator, "--sandbox", "read-only", "--ask-for-approval", "on-request")
	case "claude":
		forward := newBridge("anthropic", base, true)
		forward.token = g.token
		bridge, bridgeOrigin, _, err := startLocalServer(forward, 0)
		if err != nil {
			return 0, err
		}
		defer bridge.Close()
		command, env, err = claudeCommand(executable, dir, claudeConfig(bridgeOrigin, s), env, true)
		if err != nil {
			return 0, err
		}
		if g.token != "" {
			env["ANTHROPIC_AUTH_TOKEN"] = g.token
		}
		command = append(command, "--system-prompt", "You are the Kizuna coordinator. Inspect files with Read and delegate to the configured specialists when useful. Explain your findings and respect the user’s scope.")
	}
	return c.runClient(command, env, "")
}

func claudeCommand(executable, dir string, data object, inherited map[string]string, interactive bool) ([]string, map[string]string, error) {
	const sandbox = "/usr/bin/sandbox-exec"
	if runtime.GOOS != "darwin" {
		return nil, nil, errors.New("macOS sandbox-exec is required to restrict network access")
	}
	if info, err := os.Stat(sandbox); err != nil || !info.Mode().IsRegular() {
		return nil, nil, errors.New("macOS sandbox-exec is required to restrict network access")
	}
	origin, err := clientURL(str(data["bridge"]), "", true)
	if err != nil {
		return nil, nil, err
	}
	u, _ := url.Parse(origin)
	n, ok := integer(data["context"])
	if !ok || n <= 0 {
		return nil, nil, errors.New("invalid Claude context")
	}
	profile := fmt.Sprintf("(version 1) (allow default) (deny network-outbound) (deny mach-lookup (global-name \"com.apple.securityd\")) (allow network-outbound (remote tcp \"localhost:%s\"))", u.Port())
	env := map[string]string{"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": dir, "TMPDIR": dir,
		"ANTHROPIC_BASE_URL": origin, "MAX_THINKING_TOKENS": "0", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
		"CLAUDE_CODE_EFFORT_LEVEL": "auto", "CLAUDE_CODE_MAX_CONTEXT_TOKENS": strconv.Itoa(n), "DISABLE_TELEMETRY": "1",
		"DISABLE_ERROR_REPORTING": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NO_PROXY": "127.0.0.1,localhost,::1",
		"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}
	if interactive {
		env["ANTHROPIC_AUTH_TOKEN"] = "local-not-a-credential"
		for _, name := range []string{"PATH", "TERM", "COLORTERM", "LANG", "LC_ALL"} {
			if value, ok := inherited[name]; ok {
				env[name] = value
			}
		}
	} else {
		env["ANTHROPIC_API_KEY"] = "local-not-a-credential"
	}
	agentData, err := json.Marshal(data["agents"])
	if err != nil {
		return nil, nil, err
	}
	return []string{sandbox, "-p", profile, executable, "--restricted", "--strict-mcp-config",
		"--tools", "Agent,Read", "--allowedTools", "Read", "--permission-mode", "dontAsk",
		"--model", str(data["model"]), "--agents", string(agentData)}, env, nil
}

func (c cli) runClient(command []string, env map[string]string, dir string) (int, error) {
	cmd := exec.CommandContext(c.ctx, command[0], command[1:]...)
	cmd.Dir, cmd.Env = dir, envList(env)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = c.in, c.out, c.err
	err := cmd.Run()
	if c.ctx.Err() != nil {
		return 130, nil
	}
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			return childExit(-int(status.Signal())), nil
		}
		return exit.ExitCode(), nil
	}
	return 0, err
}

func (c cli) claudeRun(args []string) (int, error) {
	f := c.flags("claude-run --destination DIR --workspace DIR --claude FILE --prompt TEXT --claude-code-no-cache", "Run Claude Code using an installed adapter.")
	destination := f.String("destination", "", "Absolute adapter directory")
	workspace := f.String("workspace", "", "Absolute workspace directory")
	executable := f.String("claude", "", "Absolute Claude Code executable")
	prompt := f.String("prompt", "", "Prompt for the one-shot session")
	ack := f.Bool("claude-code-no-cache", false, "Acknowledge compatibility mode without caching")
	if _, err := parseFlags(f, args, 0); err != nil {
		return 0, err
	}
	if !*ack || *prompt == "" || !filepath.IsAbs(*workspace) || !filepath.IsAbs(*executable) {
		return 0, usageError("workspace, Claude executable, prompt and --claude-code-no-cache are required")
	}
	if err := privateDirectory(*destination); err != nil {
		return 0, err
	}
	info, err := os.Stat(*workspace)
	if err != nil || !info.IsDir() {
		return 0, errors.New("workspace must be an existing directory")
	}
	info, err = os.Stat(*executable)
	if err != nil || !info.Mode().IsRegular() {
		return 0, errors.New("Claude executable must be an existing file")
	}
	files, err := installedFiles("claude", *destination)
	if err != nil {
		return 0, err
	}
	doc, err := decodeObject(files["adapter.json"])
	if err != nil {
		return 0, err
	}
	home, err := os.MkdirTemp("", "kizuna-claude-home-")
	if err != nil {
		return 0, err
	}
	defer os.RemoveAll(home)
	command, env, err := claudeCommand(*executable, home, doc, nil, false)
	if err != nil {
		return 0, err
	}
	command = append(command, "--no-session-persistence", "--max-turns", "10", "-p", *prompt)
	return c.runClient(command, env, *workspace)
}

func privateDirectory(dir string) error                  { return commonfiles.PrivateDirectory(dir) }
func readRegular(path string, max int64) ([]byte, error) { return commonfiles.ReadRegular(path, max) }
func digest(raw []byte) string                           { return commonfiles.Digest(raw) }
