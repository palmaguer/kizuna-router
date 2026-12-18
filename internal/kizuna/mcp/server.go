package mcp

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"

	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
	"github.com/palmaguer/kizuna-router/internal/kizuna/approved"
)

type mcpPolicy struct {
	workspace string
	path      string
	checks    map[string]approved.Check
	patches   map[string]approved.Patch
}

const mcpServerName = "kizuna"

type mcpToolSpec struct {
	name, argument, description, instruction string
	roles                                    []string
}

var mcpTools = []mcpToolSpec{
	{"qa_list", "", "List the operator-approved checks, commands and timeouts.", "discover approved checks", []string{"coordinator", "qa"}},
	{"qa_run", "check", "Run an operator-approved check in the macOS QA sandbox.", "run an operator-approved check and record its run_id in the handoff", []string{"qa"}},
	{"qa_result", "run_id", "Read an earlier QA result by run ID.", "look up recorded QA evidence by run_id", []string{"coordinator", "qa"}},
	{"docs_preview", "patch_id", "Preview an approved Markdown diff and validate its preimage.", "preview an operator-approved patch before applying it", []string{"docs"}},
	{"docs_apply", "patch_id", "Apply an exact operator-approved Markdown patch.", "apply only the previewed, operator-approved patch", []string{"docs"}},
	{"plan_status", "path", "Read an Avalanche Markdown plan in docs/plans and summarize its checklist.", "review the plan checklist and its recorded evidence", []string{"coordinator", "docs"}},
}

func inside(root, path string) bool {
	rel, err := filepath.Rel(root, path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

func policyFile(path string) (string, object, error) {
	if !filepath.IsAbs(path) {
		return "", nil, errors.New("policy and manifest must be absolute regular files")
	}
	raw, err := commonfiles.ReadRegular(path, jsondata.MaxInput)
	if err != nil {
		return "", nil, err
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return "", nil, err
	}
	doc, err := jsondata.DecodeObject(raw)
	return resolved, doc, err
}

func loadPolicy(path string, installing bool) (mcpPolicy, error) {
	p := mcpPolicy{checks: map[string]approved.Check{}, patches: map[string]approved.Patch{}}
	policyPath, doc, err := policyFile(path)
	if err != nil {
		return p, err
	}
	p.path = policyPath
	expected := []string{"workspace", "manifest", "checks", "patches"}
	if !jsondata.HasOnlyFields(doc, expected...) || len(doc) != len(expected) {
		return p, errors.New("invalid policy keys")
	}
	root := jsondata.AsString(doc["workspace"])
	if err := commonfiles.PrivateDirectory(root); err != nil {
		return p, err
	}
	p.workspace, err = filepath.EvalSymlinks(root)
	if err != nil {
		return p, err
	}
	manifestPath, manifest, err := policyFile(jsondata.AsString(doc["manifest"]))
	if err != nil {
		return p, err
	}
	if inside(p.workspace, policyPath) || inside(p.workspace, manifestPath) {
		return p, errors.New("policy and manifest must be outside workspace")
	}
	names := jsondata.AsArray(doc["checks"])
	if names == nil {
		return p, errors.New("checks must be a list of unique names")
	}
	for _, v := range names {
		name := jsondata.AsString(v)
		if name == "" || p.checks[name].Args != nil {
			return p, errors.New("checks must be a list of unique names")
		}
		check, err := approved.ParseCheck(jsondata.AsObject(manifest[name]), true)
		if err != nil {
			return p, fmt.Errorf("invalid approved check %s: %w", name, err)
		}
		p.checks[name] = check
	}
	patches := jsondata.AsObject(doc["patches"])
	if patches == nil {
		return p, errors.New("patches must be an object")
	}
	for id, v := range patches {
		m := jsondata.AsObject(v)
		patch := approved.Patch{Path: jsondata.AsString(m["path"]), Hash: jsondata.AsString(m["preimage_sha256"]), Diff: jsondata.AsString(m["diff"])}
		_, hashErr := hex.DecodeString(patch.Hash)
		if id == "" || !jsondata.HasOnlyFields(m, "path", "preimage_sha256", "diff") || len(patch.Hash) != 64 ||
			hashErr != nil || strings.ToLower(patch.Hash) != patch.Hash {
			return p, errors.New("invalid patch")
		}
		_, err := approved.ApplyMarkdown(p.workspace, patch, false)
		if err != nil && (installing || !errors.Is(err, approved.ErrStalePreimage)) {
			return p, err
		}
		p.patches[id] = patch
	}
	return p, nil
}

// ConfigureOpenCode adds the bridge and its tool permissions to an OpenCode configuration.
func ConfigureOpenCode(config map[string]any, dir, file string, agentIDs map[string]string) error {
	p, err := loadPolicy(file, true)
	if err != nil {
		return err
	}
	destination, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return err
	}
	if destination != p.workspace {
		return errors.New("policy workspace must match destination")
	}
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	policy, err := filepath.EvalSymlinks(file)
	if err != nil {
		return err
	}
	config["mcp"] = object{mcpServerName: object{"type": "local", "enabled": true,
		"command": []string{executable, "mcp", "--policy", policy}}}
	agents := jsondata.AsObject(config["agents"])
	for _, tool := range mcpTools {
		action := mcpServerName + "_" + tool.name
		for _, role := range tool.roles {
			agent := jsondata.AsObject(agents[agentIDs[role]])
			agent["permissions"] = append(jsondata.AsArray(agent["permissions"]), object{
				"action": action, "resource": "*", "effect": "allow",
			})
			agent["system"] = jsondata.AsString(agent["system"]) + " Use " + action + " to " + tool.instruction + "."
		}
	}
	return nil
}

const qaProfile = `(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "SCRATCH")))
(deny file-read* (subpath (param "HOME_DIR")))
(allow file-read* (subpath (param "WORKSPACE")) (subpath (param "SCRATCH")))`

func sandboxedCheck(ctx context.Context, root, name string, check approved.Check) object {
	fail := func(err error) object {
		return object{"check": name, "argv": check.Args, "workspace": root, "exit_code": 125, "ok": false,
			"timed_out": false, "stdout": "", "stderr": "sandbox setup failed: " + err.Error(),
			"stdout_truncated": false, "stderr_truncated": false}
	}
	if runtime.GOOS != "darwin" {
		return fail(errors.New("macOS sandbox-exec unavailable"))
	}
	const sandbox = "/usr/bin/sandbox-exec"
	if info, err := os.Stat(sandbox); err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return fail(errors.New("macOS sandbox-exec unavailable"))
	}
	dir, err := os.MkdirTemp("", "kizuna-qa-")
	if err != nil {
		return fail(err)
	}
	defer os.RemoveAll(dir)
	scratch, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return fail(err)
	}
	if inside(root, scratch) {
		return fail(errors.New("scratch must be outside workspace"))
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return fail(err)
	}
	home, err = filepath.EvalSymlinks(home)
	if err != nil {
		return fail(err)
	}
	env := []string{"PATH=/usr/bin:/bin:/usr/sbin:/sbin", "HOME=" + scratch, "TMPDIR=" + scratch,
		"PYTHONDONTWRITEBYTECODE=1", "PYTHONNOUSERSITE=1", "LANG=C.UTF-8"}
	args := append([]string{sandbox, "-p", qaProfile, "-D", "SCRATCH=" + scratch, "-D", "WORKSPACE=" + root, "-D", "HOME_DIR=" + home, "--"}, check.Args...)
	result, err := approved.Run(ctx, root, name, args, check.Timeout, env)
	if err != nil {
		return fail(err)
	}
	result["argv"] = check.Args
	return result
}

func mcpTool(name, field, description string) object {
	properties := object{}
	required := []string{}
	if field != "" {
		properties[field] = object{"type": "string"}
		required = append(required, field)
	}
	return object{"name": name, "description": description, "inputSchema": object{"type": "object",
		"properties": properties, "required": required, "additionalProperties": false}}
}

func mcpResult(text string, failed bool) object {
	return object{"content": []any{object{"type": "text", "text": text}}, "isError": failed}
}

func mcpJSON(result object, failed bool) object {
	raw, err := json.Marshal(result)
	if err != nil {
		return mcpResult(err.Error(), true)
	}
	return mcpResult(string(raw), failed)
}

func (p mcpPolicy) call(ctx context.Context, params object) object {
	if !jsondata.HasOnlyFields(params, "name", "arguments", "_meta") {
		return mcpResult("invalid tool call", true)
	}
	if meta, present := params["_meta"]; present && jsondata.AsObject(meta) == nil {
		return mcpResult("invalid tool call", true)
	}
	name := jsondata.AsString(params["name"])
	index := slices.IndexFunc(mcpTools, func(tool mcpToolSpec) bool { return tool.name == name })
	if index < 0 {
		return mcpResult("unknown tool", true)
	}
	field := mcpTools[index].argument
	args := requestParams(params, "arguments")
	argument := jsondata.AsString(args[field])
	if args == nil || field == "" && len(args) != 0 || field != "" && (len(args) != 1 || !jsondata.Nonblank(argument)) {
		return mcpResult("invalid tool arguments", true)
	}
	switch name {
	case "qa_list":
		return mcpJSON(p.listChecks(), false)
	case "qa_run":
		return p.runApprovedCheck(ctx, argument)
	case "qa_result":
		result, err := p.readQAResult(argument)
		if err != nil {
			return mcpResult(err.Error(), true)
		}
		return mcpJSON(result, false)
	case "docs_preview", "docs_apply":
		patch, ok := p.patches[argument]
		if !ok {
			return mcpResult("patch is not approved", true)
		}
		out, err := approved.ApplyMarkdown(p.workspace, patch, name == "docs_apply")
		if err != nil {
			return mcpResult(err.Error(), true)
		}
		return mcpResult(out, false)
	case "plan_status":
		status, err := planStatus(p.workspace, argument)
		if err != nil {
			return mcpResult(err.Error(), true)
		}
		return mcpJSON(status, false)
	default:
		return mcpResult("unknown tool", true)
	}
}

func mcpID(id any) bool {
	switch v := id.(type) {
	case nil, string:
		return true
	case json.Number:
		_, err := v.Float64()
		return err == nil
	default:
		return false
	}
}

// Serve runs the Kizuna MCP protocol on the supplied streams.
func Serve(ctx context.Context, input io.Reader, output io.Writer, path string) error {
	policy, err := loadPolicy(path, false)
	if err != nil {
		return err
	}
	in, out := bufio.NewReader(input), json.NewEncoder(output)
	initialized := false
	for ctx.Err() == nil {
		line, failed, err := mcpLine(in)
		if errors.Is(err, io.EOF) && len(line) == 0 && !failed {
			return nil
		}
		if err != nil && !errors.Is(err, io.EOF) {
			return err
		}
		doc, decodeErr := jsondata.Decode(line)
		req := jsondata.AsObject(doc)
		reply := object{"jsonrpc": "2.0"}
		id, hasID := req["id"]
		reply["id"] = id
		params := requestParams(req, "params")
		method := jsondata.AsString(req["method"])
		switch {
		case failed || decodeErr != nil:
			reply["id"], reply["error"] = nil, object{"code": -32700, "message": "Parse error"}
		case req["jsonrpc"] != "2.0" || !jsondata.IsString(req["method"]) || hasID && (!mcpID(id) || params == nil):
			if !mcpID(id) {
				reply["id"] = nil
			}
			reply["error"] = object{"code": -32600, "message": "invalid request"}
		case !hasID:
			continue
		case method == "initialize":
			version, client := params["protocolVersion"], jsondata.AsObject(params["clientInfo"])
			if !jsondata.IsString(version) || jsondata.AsObject(params["capabilities"]) == nil || !jsondata.IsString(client["name"]) || !jsondata.IsString(client["version"]) {
				reply["error"] = object{"code": -32600, "message": "invalid initialize params"}
				break
			}
			initialized = true
			if !slices.Contains([]string{"2024-11-05", "2025-03-26", "2025-06-18"}, jsondata.AsString(version)) {
				version = "2025-03-26"
			}
			reply["result"] = object{"protocolVersion": version, "capabilities": object{"tools": object{}},
				"serverInfo": object{"name": "kizuna", "version": "1.0"}}
		case !initialized:
			reply["error"] = object{"code": -32600, "message": "initialize first"}
		case method == "tools/list":
			tools := make([]object, 0, len(mcpTools))
			for _, tool := range mcpTools {
				tools = append(tools, mcpTool(tool.name, tool.argument, tool.description))
			}
			reply["result"] = object{"tools": tools}
		case method == "tools/call":
			reply["result"] = policy.call(ctx, params)
		default:
			reply["error"] = object{"code": -32601, "message": "Method not found"}
		}
		if err := out.Encode(reply); err != nil {
			return err
		}
	}
	return ctx.Err()
}

func mcpLine(in *bufio.Reader) ([]byte, bool, error) {
	var line []byte
	failed := false
	for {
		part, err := in.ReadSlice('\n')
		if !failed && len(line)+len(part) <= jsondata.MaxInput {
			line = append(line, part...)
		} else {
			failed = true
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return line, failed, err
		}
	}
}

type object = map[string]any

func requestParams(request object, field string) object {
	value, present := request[field]
	if !present {
		return object{}
	}
	return jsondata.AsObject(value)
}
