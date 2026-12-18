package kizuna

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

func fixture(t *testing.T, endpoint string, connected bool) (settings, string) {
	t.Helper()
	doc, err := readObject("../../tests/fixtures/canonical-switch.json")
	if err != nil {
		t.Fatal(err)
	}
	for _, v := range obj(doc["providers"]) {
		obj(v)["endpoint"] = endpoint
	}
	if connected {
		doc["connection"] = object{"name": "fixture", "fallback": "heavy_a"}
	}
	s, err := parseSettings(doc)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "runtime.json")
	if err := writeConfig(path, doc, nil); err != nil {
		t.Fatal(err)
	}
	return s, path
}

type fakeOllama struct {
	mu         sync.Mutex
	installed  map[string]string
	loaded     map[string]int
	events     []string
	wrongModel bool
}

func (f *fakeOllama) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	switch r.URL.Path {
	case "/api/tags":
		tags := []object{}
		for _, tag := range keys(f.installed) {
			tags = append(tags, object{"model": tag, "digest": f.installed[tag]})
		}
		jsonResponse(w, 200, object{"models": tags})
	case "/api/ps":
		rows := []object{}
		for _, tag := range keys(f.loaded) {
			rows = append(rows, object{"model": tag, "digest": f.installed[tag], "context_length": f.loaded[tag]})
		}
		jsonResponse(w, 200, object{"models": rows})
	case "/api/generate", "/api/chat":
		body, err := requestBody(r)
		if err != nil {
			w.WriteHeader(400)
			return
		}
		tag := str(body["model"])
		switch r.URL.Path {
		case "/api/generate":
			options := obj(body["options"])
			if options == nil {
				delete(f.loaded, tag)
				f.events = append(f.events, "stop "+tag)
			} else {
				n, _ := integer(options["num_ctx"])
				f.loaded[tag] = n
				f.events = append(f.events, "load "+tag)
			}
			jsonResponse(w, 200, object{"model": tag, "done": true})
		case "/api/chat":
			f.events = append(f.events, "chat "+tag)
			if f.wrongModel {
				tag = "wrong-model"
			}
			payload := object{"model": tag, "done": true, "done_reason": "stop", "eval_count": 3, "prompt_eval_count": 4,
				"message": object{"role": "assistant", "content": "hello from fixture"}}
			if body["stream"] == true {
				_ = json.NewEncoder(w).Encode(payload)
			} else {
				jsonResponse(w, 200, payload)
			}
		}
	default:
		w.WriteHeader(404)
	}
}

func testCLI(t *testing.T, input string, args ...string) (int, string, string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	var output, stderr bytes.Buffer
	code := RunCLI(ctx, args, strings.NewReader(input), &output, &stderr)
	return code, output.String(), stderr.String()
}

func TestCanonicalRuntimeCommands(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	fake := &fakeOllama{installed: map[string]string{"fixture-light:1": "light", "fixture-a:1": "a", "fixture-b:1": "b"},
		loaded: map[string]int{"fixture-light:1": 4096, "fixture-a:1": 8192}}
	upstream := httptest.NewServer(fake)
	defer upstream.Close()
	_, path := fixture(t, upstream.URL, false)
	code, output, stderr := testCLI(t, "", "switch", "architect", "--allow-unload", "--config-file", path)
	if code != 0 || !strings.Contains(output, "\"fixture-b:1\"") {
		t.Fatalf("switch = %d, %s, %s", code, output, stderr)
	}
	code, output, stderr = testCLI(t, "fixture task", "run", "architect", "--input", "-", "--config-file", path)
	if code != 0 || !strings.Contains(output, "hello from fixture") {
		t.Fatalf("run = %d, %s, %s", code, output, stderr)
	}
	fake.mu.Lock()
	events := slices.Clone(fake.events)
	fake.wrongModel = true
	fake.mu.Unlock()
	if !slices.Equal(events, []string{"stop fixture-a:1", "load fixture-b:1", "chat fixture-b:1"}) {
		t.Fatalf("unexpected operations: %v", events)
	}
	code, _, stderr = testCLI(t, "fixture task", "run", "architect", "--input", "-", "--config-file", path)
	if code != 1 || !strings.Contains(stderr, "could not be verified") {
		t.Fatalf("incorrect model = %d, %s", code, stderr)
	}
	code, output, stderr = testCLI(t, "", "status", "--config-file", path)
	if code != 0 || !strings.Contains(output, "\"action\": \"chat\"") {
		t.Fatalf("status = %d, %s, %s", code, output, stderr)
	}
	code, output, stderr = testCLI(t, "", "recover", "--confirm-idle", "--config-file", path)
	if code != 0 || !strings.Contains(output, "\"heavy\"") {
		t.Fatalf("recover = %d, %s, %s", code, output, stderr)
	}
	private := filepath.Join(os.Getenv("HOME"), ".local", "state", "yama-agents")
	if _, err := os.Lstat(filepath.Join(private, "heavy.pending")); !os.IsNotExist(err) {
		t.Fatalf("marker remains after recovery: %v", err)
	}
}

func post(t *testing.T, endpoint string, doc object) (*http.Response, string) {
	t.Helper()
	raw, err := json.Marshal(doc)
	if err != nil {
		t.Fatal(err)
	}
	client := &http.Client{Timeout: 4 * time.Second}
	res, err := client.Post(endpoint, "application/json", bytes.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	result, err := io.ReadAll(res.Body)
	if err != nil {
		t.Fatal(err)
	}
	return res, string(result)
}

func TestGatewayAndBridgesFallback(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	fake := &fakeOllama{installed: map[string]string{"fixture-light:1": "light", "fixture-a:1": "a"},
		loaded: map[string]int{"fixture-light:1": 4096, "fixture-a:1": 8192}}
	upstream := httptest.NewServer(fake)
	defer upstream.Close()
	s, path := fixture(t, upstream.URL, true)
	gw := httptest.NewServer(&gateway{controller: newController(s), wait: 2 * time.Second, maxWaiters: 4, log: io.Discard})
	defer gw.Close()

	prefix := object{"model": "fixture-b:1", "stream": true, "messages": []any{object{"role": "user", "content": "hello"}}}
	prefix["stream_options"] = object{"include_usage": true}
	res, body := post(t, gw.URL+"/v1/chat/completions", prefix)
	if res.StatusCode != 200 || res.Header.Get(fallbackHeader) != "fixture-a:1" || !strings.Contains(body, "\"total_tokens\":7") ||
		!strings.Contains(body, "fixture-b:1") || !strings.Contains(body, "data: [DONE]") {
		t.Fatalf("gateway fallback = %d, %v, %s", res.StatusCode, res.Header, body)
	}
	responseBridge := httptest.NewServer(newBridge("responses", gw.URL+"/v1", false))
	defer responseBridge.Close()
	responses := object{"model": "fixture-b:1", "stream": true, "input": []any{object{"role": "user", "content": "hello"}}}
	res, body = post(t, responseBridge.URL+"/v1/responses", responses)
	if res.StatusCode != 200 || res.Header.Get(fallbackHeader) != "fixture-a:1" || !strings.Contains(body, "response.completed") {
		t.Fatalf("Responses fallback = %d, %s", res.StatusCode, body)
	}
	anthropic := httptest.NewServer(newBridge("anthropic", gw.URL+"/v1", true))
	defer anthropic.Close()
	delete(prefix, "stream_options")
	prefix["max_tokens"] = 42
	res, body = post(t, anthropic.URL+"/v1/messages?beta=true", prefix)
	if res.StatusCode != 200 || res.Header.Get(fallbackHeader) != "fixture-a:1" || !strings.Contains(body, "message_stop") {
		t.Fatalf("Anthropic fallback = %d, %s", res.StatusCode, body)
	}
	dst := t.TempDir()
	code, _, stderr := testCLI(t, "", "install", "opencode", "--destination", dst, "--gateway", gw.URL+"/v1", "--config-file", path)
	if code != 0 {
		t.Fatalf("OpenCode install = %d, %s", code, stderr)
	}
	config, err := readObject(filepath.Join(dst, "opencode.json"))
	if err != nil || obj(obj(config["agent"])["architect"])["model"] != "kizuna/fixture-b:1" {
		t.Fatalf("OpenCode config = %v, %v", config, err)
	}
	fake.mu.Lock()
	delete(fake.installed, "fixture-a:1")
	delete(fake.loaded, "fixture-a:1")
	fake.mu.Unlock()
	res, _ = post(t, responseBridge.URL+"/v1/responses", responses)
	if res.StatusCode != 424 {
		t.Fatalf("missing models should return 424, got %d", res.StatusCode)
	}
	fake.mu.Lock()
	fake.installed["fixture-a:1"] = "a"
	fake.loaded["fixture-a:1"] = 8192
	fake.mu.Unlock()
	res, _ = post(t, responseBridge.URL+"/v1/responses", responses)
	if res.StatusCode != 200 {
		t.Fatalf("424 must leave the bridge available, got %d", res.StatusCode)
	}
}

func TestBridgeLatchesUnverifiedStream(t *testing.T) {
	failed := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer failed.Close()
	b := newBridge("responses", failed.URL+"/v1", false)
	server := httptest.NewServer(b)
	defer server.Close()
	request := object{"model": "fixture", "stream": true, "input": []any{object{"role": "user", "content": "hello"}}}
	for _, want := range []int{502, 503} {
		res, body := post(t, server.URL+"/v1/responses", request)
		if res.StatusCode != want || strings.Contains(body, "response.completed") {
			t.Fatalf("incomplete stream got %d, want %d: %s", res.StatusCode, want, body)
		}
	}
}

func TestLMStudioManualRolesAndInstances(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("LM_API_TOKEN", "test-token")
	var requests []string
	mu := sync.Mutex{}
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		requests = append(requests, r.URL.Path)
		if r.Header.Get("Authorization") != "Bearer test-token" {
			w.WriteHeader(401)
			return
		}
		switch r.URL.Path {
		case "/api/v1/models":
			jsonResponse(w, 200, object{"models": []any{object{"key": "local", "type": "llm", "loaded_instances": []any{
				object{"id": "local-instance", "config": object{"context_length": 4096}},
			}}}})
		case "/v1/chat/completions":
			request, err := requestBody(r)
			if err != nil || request["model"] != "local-instance" {
				w.WriteHeader(400)
				return
			}
			jsonResponse(w, 200, object{"model": "local-instance", "choices": []any{object{"finish_reason": "stop",
				"message": object{"role": "assistant", "content": "studio reply"}}}})
		default:
			w.WriteHeader(404)
		}
	}))
	server.Config.ErrorLog = log.New(io.Discard, "", 0)
	server.Start()
	defer server.Close()
	path := filepath.Join(t.TempDir(), "runtime.json")
	doc := object{"providers": object{"local": object{"type": "lmstudio", "model": "local", "endpoint": server.URL, "weight": "light", "context": 4096}},
		"roles": object{"coordinator": "local", "architect": "local", "developer": "local", "qa": "local", "docs": "local"}}
	if err := writeConfig(path, doc, nil); err != nil {
		t.Fatal(err)
	}
	code, output, stderr := testCLI(t, "task", "run", "coordinator", "--input", "-", "--config-file", path)
	if code != 0 || !strings.Contains(output, "studio reply") || !strings.Contains(output, "inventory_fingerprint") {
		t.Fatalf("LM Studio run = %d, %s, %s", code, output, stderr)
	}
	mu.Lock()
	defer mu.Unlock()
	if !slices.Contains(requests, "/v1/chat/completions") {
		t.Fatalf("LM Studio inference was not requested: %v", requests)
	}
}

func TestInstallRefusesModifiedFiles(t *testing.T) {
	_, config := fixture(t, "http://127.0.0.1:1", false)
	destination := t.TempDir()
	code, _, errText := testCLI(t, "", "install", "pi", "--destination", destination, "--gateway", "http://127.0.0.1:11435/v1", "--config-file", config)
	if code != 0 {
		t.Fatal(errText)
	}
	target := filepath.Join(destination, "settings.json")
	if err := os.WriteFile(target, []byte("custom settings"), 0600); err != nil {
		t.Fatal(err)
	}
	code, _, _ = testCLI(t, "", "uninstall", "pi", "--destination", destination)
	if code != 1 {
		t.Fatalf("uninstall of modified settings returned %d", code)
	}
	raw, err := os.ReadFile(target)
	if err != nil || string(raw) != "custom settings" {
		t.Fatalf("modified settings lost: %s, %v", raw, err)
	}
}

func TestQAExitCodeAndTimeout(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "checks.json")
	if err := os.WriteFile(path, []byte(`{"fail":{"argv":["/bin/sh","-c","printf fixture; exit 7"]},"wait":{"argv":["/bin/sleep","5"],"timeout":0.05}}`), 0600); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]int{"fail": 7, "wait": 124} {
		code, out, stderr := testCLI(t, "", "qa", name, "--manifest", path, "--workspace", dir)
		if code != want {
			t.Fatalf("qa %s returned %d, want %d: %s / %s", name, code, want, out, stderr)
		}
	}
}

func TestConnectUsesDefaultRuntimeWithoutReplacingIt(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, "config"))
	upstream := httptest.NewServer(&fakeOllama{installed: map[string]string{"light:1": "light", "heavy:1": "heavy"}})
	defer upstream.Close()
	args := []string{"connect", "--name", "fixture", "--endpoint", upstream.URL, "--assign", "coordinator=light:1",
		"--assign", "architect=heavy:1", "--assign", "developer=heavy:1", "--assign", "qa=light:1", "--assign", "docs=light:1",
		"--fallback", "heavy:1"}
	if code, _, stderr := testCLI(t, "", append(slices.Clone(args), "--dry-run")...); code != 0 {
		t.Fatal(stderr)
	}
	if _, err := os.Stat(configPath()); !os.IsNotExist(err) {
		t.Fatalf("dry run wrote config: %v", err)
	}
	if code, _, stderr := testCLI(t, "", args...); code != 0 {
		t.Fatal(stderr)
	}
	if code, _, _ := testCLI(t, "", args...); code == 0 {
		t.Fatal("connect unexpectedly replaced the runtime config")
	}
	if code, output, stderr := testCLI(t, "", "config", "show"); code != 0 || !strings.Contains(output, "heavy:1") {
		t.Fatalf("config show = %d, %s, %s", code, output, stderr)
	}
}

func TestMCPRequiresApprovalAndAppliesMatchingPreimage(t *testing.T) {
	root := t.TempDir()
	target := filepath.Join(root, "note.md")
	original := []byte("before\n")
	if err := os.WriteFile(target, original, 0600); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	manifest := filepath.Join(dir, "manifest.json")
	policy := filepath.Join(dir, "policy.json")
	if err := writeConfig(manifest, object{"smoke": object{"argv": []string{"/bin/true"}, "timeout": 2}}, nil); err != nil {
		t.Fatal(err)
	}
	doc := object{"workspace": root, "manifest": manifest, "checks": []string{"smoke"},
		"patches": object{"note": object{"path": "note.md", "preimage_sha256": digest(original),
			"diff": "--- a/note.md\n+++ b/note.md\n@@ -1 +1 @@\n-before\n+after\n"}}}
	if err := writeConfig(policy, doc, nil); err != nil {
		t.Fatal(err)
	}
	input := strings.Join([]string{
		`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}}}`,
		`{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"kizuna_docs_apply","arguments":{"patch_id":"other"}}}`,
		`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"kizuna_docs_apply","arguments":{"patch_id":"note"}}}`,
		`{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"kizuna_docs_apply","arguments":{"patch_id":"note"}}}`,
	}, "\n")
	code, output, stderr := testCLI(t, input, "mcp", "--policy", policy)
	if code != 0 || !strings.Contains(output, "patch is not approved") || !strings.Contains(output, "APPLIED note.md") ||
		!strings.Contains(output, "stale preimage") {
		t.Fatalf("MCP = %d, %s, %s", code, output, stderr)
	}
	raw, err := os.ReadFile(target)
	if err != nil || string(raw) != "after\n" {
		t.Fatalf("approved patch was not applied: %q, %v", raw, err)
	}
}

func TestClientSessionLaunchers(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("LM_API_TOKEN", "must-not-reach-client")
	t.Setenv("TMPDIR", t.TempDir())
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("KIZUNA_TEST_HELPER", exe)
	for _, client := range []string{"pi", "opencode", "codex"} {
		script := []byte("#!/bin/sh\nexec \"$KIZUNA_TEST_HELPER\" -test.run='^TestClientProcess$' -- " + client + " \"$@\"\n")
		if err := os.WriteFile(filepath.Join(dir, client), script, 0700); err != nil {
			t.Fatal(err)
		}
	}
	upstream := httptest.NewServer(&fakeOllama{installed: map[string]string{"fixture-light:1": "light"}, loaded: map[string]int{"fixture-light:1": 4096}})
	defer upstream.Close()
	_, path := fixture(t, upstream.URL, false)
	for _, client := range []string{"pi", "opencode", "codex"} {
		code, output, stderr := testCLI(t, "", client, "--config-file", path)
		if code != 7 || !strings.Contains(output, "fixture routed") {
			t.Fatalf("%s returned %d, stdout=%s stderr=%s", client, code, output, stderr)
		}
		entries, err := os.ReadDir(os.Getenv("TMPDIR"))
		if err != nil || len(entries) != 0 {
			t.Fatalf("%s leaked a session directory: %v, %v", client, entries, err)
		}
	}
}

func TestClientProcess(t *testing.T) {
	if os.Getenv("KIZUNA_TEST_HELPER") == "" {
		return
	}
	marker := slices.Index(os.Args, "--")
	if marker == -1 || marker+1 >= len(os.Args) {
		t.Fatal("missing fixture client")
	}
	client, args := os.Args[marker+1], os.Args[marker+2:]
	if os.Getenv("LM_API_TOKEN") != "" {
		t.Fatal("backend token reached child")
	}
	req := object{"model": "fixture-light:1", "messages": []any{object{"role": "user", "content": "run fixture"}}}
	var endpoint string
	switch client {
	case "pi":
		i := slices.Index(args, "--agent-dir")
		if i == -1 || i+1 >= len(args) || !slices.Contains(args, "--offline") {
			t.Fatalf("invalid Pi args: %v", args)
		}
		doc, err := readObject(filepath.Join(args[i+1], "models.json"))
		if err != nil {
			t.Fatal(err)
		}
		endpoint = str(obj(obj(doc["providers"])["kizuna"])["baseUrl"]) + "/chat/completions"
	case "opencode":
		if !slices.Contains(args, "--standalone") {
			t.Fatalf("invalid OpenCode args: %v", args)
		}
		doc, err := readObject(os.Getenv("OPENCODE_CONFIG"))
		if err != nil || doc["default_agent"] != "coordinator" {
			t.Fatalf("invalid OpenCode session configuration: %v", err)
		}
		endpoint = str(obj(obj(obj(doc["provider"])["kizuna"])["options"])["baseURL"]) + "/chat/completions"
	case "codex":
		if slices.Equal(args, []string{"debug", "models", "--bundled"}) {
			fmt.Print(`{"models":[{"slug":"gpt-5.5"}]}`)
			os.Exit(0)
		}
		if !slices.Contains(args, "--no-daemon") || !slices.Contains(args, "read-only") {
			t.Fatalf("invalid Codex args: %v", args)
		}
		raw, err := os.ReadFile(filepath.Join(os.Getenv("CODEX_HOME"), "config.toml"))
		if err != nil {
			t.Fatal(err)
		}
		for _, line := range strings.Split(string(raw), "\n") {
			if value, ok := strings.CutPrefix(line, "base_url = "); ok {
				endpoint = strings.Trim(value, "\"") + "/responses"
			}
		}
		req = object{"model": req["model"], "stream": true, "input": req["messages"]}
	}
	res, body := post(t, endpoint, req)
	if res.StatusCode != 200 || !strings.Contains(body, "hello from fixture") {
		t.Fatalf("session inference = %d, %s", res.StatusCode, body)
	}
	fmt.Println("fixture routed")
	os.Exit(7)
}

func TestRuntimeLocksAreShared(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	s, path := fixture(t, "http://127.0.0.1:1", false)
	release, err := newController(s).lease([]string{"light"})
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	code, _, stderr := testCLI(t, "", "switch", "architect", "--config-file", path)
	if code != 1 || !strings.Contains(stderr, "light lane busy") {
		t.Fatalf("switch acquired an occupied lane: %d, %s", code, stderr)
	}
}

func TestResponsesCustomToolUsesPinnedGrammar(t *testing.T) {
	tool, err := readObject("../../tests/fixtures/codex_apply_patch_01774.json")
	if err != nil {
		t.Fatal(err)
	}
	payload := object{"model": "fixture", "stream": true, "tools": []any{tool},
		"input": []any{object{"role": "user", "content": "inspect fixture"}}}
	tl, err := translateResponses(payload)
	if err != nil || !tl.custom["apply_patch"] || len(arr(tl.request["tools"])) != 1 {
		t.Fatalf("pinned tool not translated: %v, %v", tl, err)
	}
	if !validPatch("*** Begin Patch\n*** Update File: fixture.txt\n@@\n-before\n+after\n*** End Patch") ||
		validPatch("*** Begin Patch\n*** Delete File: ../fixture.txt\n*** End Patch") {
		t.Fatal("incorrect patch grammar validation")
	}
	obj(tool["format"])["definition"] = "different grammar"
	if _, err := translateResponses(payload); err == nil {
		t.Fatal("unpinned patch grammar was accepted")
	}
}
