package kizuna

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"
)

type approvedCheck struct {
	argv    []string
	timeout time.Duration
}

type mcpPolicy struct {
	workspace string
	checks    map[string]approvedCheck
	patches   map[string]approvedPatch
}

func inside(root, path string) bool {
	rel, err := filepath.Rel(root, path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

func policyFile(path string) (string, object, error) {
	if !filepath.IsAbs(path) {
		return "", nil, errors.New("policy and manifest must be absolute regular files")
	}
	raw, err := readRegular(path, maxInput)
	if err != nil {
		return "", nil, err
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return "", nil, err
	}
	doc, err := decodeObject(raw)
	return resolved, doc, err
}

func loadPolicy(path string) (mcpPolicy, error) {
	p := mcpPolicy{checks: map[string]approvedCheck{}, patches: map[string]approvedPatch{}}
	policyPath, data, err := policyFile(path)
	if err != nil {
		return p, err
	}
	expected := []string{"workspace", "manifest", "checks", "patches"}
	if !fields(data, expected...) || len(data) != len(expected) {
		return p, errors.New("invalid policy keys")
	}
	root := str(data["workspace"])
	if err := privateDirectory(root); err != nil {
		return p, err
	}
	p.workspace, err = filepath.EvalSymlinks(root)
	if err != nil {
		return p, err
	}
	manifestPath, manifest, err := policyFile(str(data["manifest"]))
	if err != nil {
		return p, err
	}
	if inside(p.workspace, policyPath) || inside(p.workspace, manifestPath) {
		return p, errors.New("policy and manifest must be outside workspace")
	}
	names := arr(data["checks"])
	if len(names) == 0 {
		return p, errors.New("checks must be a nonempty unique list")
	}
	for _, v := range names {
		name := str(v)
		if name == "" || p.checks[name].argv != nil {
			return p, errors.New("checks must be a nonempty unique list")
		}
		check, err := parseApprovedCheck(obj(manifest[name]), true)
		if err != nil {
			return p, fmt.Errorf("invalid approved check %s: %w", name, err)
		}
		p.checks[name] = check
	}
	patches := obj(data["patches"])
	if len(patches) == 0 {
		return p, errors.New("patches must be a nonempty object")
	}
	for id, v := range patches {
		m := obj(v)
		patch := approvedPatch{str(m["path"]), str(m["preimage_sha256"]), str(m["diff"])}
		if id == "" || !fields(m, "path", "preimage_sha256", "diff") || len(patch.hash) != 64 {
			return p, errors.New("invalid patch")
		}
		if _, err := patchMarkdown(p.workspace, patch, false); err != nil {
			return p, err
		}
		p.patches[id] = patch
	}
	return p, nil
}

func parseApprovedCheck(entry object, absolute bool) (approvedCheck, error) {
	if !fields(entry, "argv", "timeout") || len(entry) != 2 || entry["timeout"] == nil {
		return approvedCheck{}, errors.New("expected argv and timeout")
	}
	argv, err := argvList(entry["argv"])
	if err != nil {
		return approvedCheck{}, err
	}
	if absolute && !filepath.IsAbs(argv[0]) {
		return approvedCheck{}, errors.New("executable must be an absolute path")
	}
	timeout, err := checkTimeout(entry["timeout"], 300)
	return approvedCheck{argv, timeout}, err
}

func configureMCP(config object, dir, file string) error {
	p, err := loadPolicy(file)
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
	config["mcp"] = object{"kizuna": object{"type": "local", "enabled": true,
		"command": []string{executable, "mcp", "--policy", policy}}}
	agents := obj(config["agent"])
	for _, entry := range []struct{ role, tool, prompt string }{
		{"qa", "kizuna_qa_run", " Use kizuna_qa_run only for operator-approved checks."},
		{"docs", "kizuna_docs_apply", " Use kizuna_docs_apply only for operator-approved patches."},
	} {
		agent := obj(agents[entry.role])
		obj(agent["permission"])["kizuna_"+entry.tool] = "allow"
		agent["prompt"] = str(agent["prompt"]) + entry.prompt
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

func sandboxedCheck(ctx context.Context, root, name string, check approvedCheck) object {
	fail := func(err error) object {
		return object{"check": name, "argv": check.argv, "workspace": root, "exit_code": 125, "ok": false,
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
	args := append([]string{sandbox, "-p", qaProfile, "-D", "SCRATCH=" + scratch, "-D", "WORKSPACE=" + root, "-D", "HOME_DIR=" + home, "--"}, check.argv...)
	result, err := runCheck(ctx, root, name, args, check.timeout, env)
	if err != nil {
		return fail(err)
	}
	result["argv"] = check.argv
	return result
}

func mcpTool(name, field, description string) object {
	return object{"name": name, "description": description, "inputSchema": object{"type": "object",
		"properties": object{field: object{"type": "string"}}, "required": []any{field}, "additionalProperties": false}}
}

func mcpResult(text string, failed bool) object {
	return object{"content": []any{object{"type": "text", "text": text}}, "isError": failed}
}

func (p mcpPolicy) call(ctx context.Context, params object) object {
	args := obj(params["arguments"])
	if !fields(params, "name", "arguments", "_meta") || len(args) != 1 {
		return mcpResult("invalid tool call", true)
	}
	if meta, present := params["_meta"]; present && obj(meta) == nil {
		return mcpResult("invalid tool call", true)
	}
	switch params["name"] {
	case "kizuna_qa_run":
		name := str(args["check"])
		check, ok := p.checks[name]
		if !ok {
			return mcpResult("check is not approved", true)
		}
		result := sandboxedCheck(ctx, p.workspace, name, check)
		raw, err := json.Marshal(result)
		if err != nil {
			return mcpResult(err.Error(), true)
		}
		return mcpResult(string(raw), result["ok"] != true)
	case "kizuna_docs_apply":
		patch, ok := p.patches[str(args["patch_id"])]
		if !ok {
			return mcpResult("patch is not approved", true)
		}
		out, err := patchMarkdown(p.workspace, patch, true)
		if err != nil {
			return mcpResult(err.Error(), true)
		}
		return mcpResult(out, false)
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

func (c cli) mcp(args []string) error {
	f := c.flags("mcp --policy FILE", "Serve operator-approved QA and Markdown tools over JSON-RPC stdio.")
	path := f.String("policy", "", "Absolute policy JSON file")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	policy, err := loadPolicy(*path)
	if err != nil {
		return err
	}
	in, out := bufio.NewReader(c.in), json.NewEncoder(c.out)
	initialized := false
	for c.ctx.Err() == nil {
		line, failed, err := mcpLine(in)
		if errors.Is(err, io.EOF) && len(line) == 0 && !failed {
			return nil
		}
		if err != nil && !errors.Is(err, io.EOF) {
			return err
		}
		doc, decodeErr := decode(line)
		req := obj(doc)
		reply := object{"jsonrpc": "2.0"}
		id, hasID := req["id"]
		reply["id"] = id
		params := obj(get(req, "params", object{}))
		method := str(req["method"])
		switch {
		case failed || decodeErr != nil:
			reply["id"], reply["error"] = nil, object{"code": -32700, "message": "Parse error"}
		case req["jsonrpc"] != "2.0" || !validText(req["method"]) || hasID && (!mcpID(id) || params == nil):
			if !mcpID(id) {
				reply["id"] = nil
			}
			reply["error"] = object{"code": -32600, "message": "invalid request"}
		case !hasID:
			continue
		case method == "initialize":
			version, client := params["protocolVersion"], obj(params["clientInfo"])
			if !validText(version) || obj(params["capabilities"]) == nil || !validText(client["name"]) || !validText(client["version"]) {
				reply["error"] = object{"code": -32600, "message": "invalid initialize params"}
				break
			}
			initialized = true
			if !slices.Contains([]string{"2024-11-05", "2025-03-26", "2025-06-18"}, str(version)) {
				version = "2025-03-26"
			}
			reply["result"] = object{"protocolVersion": version, "capabilities": object{"tools": object{}},
				"serverInfo": object{"name": "kizuna", "version": "1.0"}}
		case !initialized:
			reply["error"] = object{"code": -32600, "message": "initialize first"}
		case method == "tools/list":
			reply["result"] = object{"tools": []any{
				mcpTool("kizuna_qa_run", "check", "Run an operator-approved check in the macOS QA sandbox."),
				mcpTool("kizuna_docs_apply", "patch_id", "Apply an exact operator-approved Markdown patch."),
			}}
		case method == "tools/call":
			reply["result"] = policy.call(c.ctx, params)
		default:
			reply["error"] = object{"code": -32601, "message": "Method not found"}
		}
		if err := out.Encode(reply); err != nil {
			return err
		}
	}
	return c.ctx.Err()
}

func mcpLine(in *bufio.Reader) ([]byte, bool, error) {
	var line []byte
	failed := false
	for {
		part, err := in.ReadSlice('\n')
		if !failed && len(line)+len(part) <= maxInput {
			line = append(line, part...)
		} else {
			failed = true
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return line, failed, err
		}
	}
}
