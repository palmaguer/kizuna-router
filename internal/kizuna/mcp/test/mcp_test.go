package mcp_test

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
	"github.com/palmaguer/kizuna-router/internal/kizuna"
)

type object = map[string]any

func TestMCPRequiresApprovalAndAppliesMatchingPreimage(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	root := t.TempDir()
	_, gitInitErr := exec.Command("/usr/bin/git", "-C", root, "init", "--quiet").CombinedOutput()
	target := filepath.Join(root, "note.md")
	original := []byte("before\n")
	if err := os.WriteFile(target, original, 0600); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	manifest := filepath.Join(dir, "manifest.json")
	policy := filepath.Join(dir, "policy.json")
	if err := commonfiles.CreateJSON(manifest, object{
		"smoke":   object{"argv": []string{"/bin/true"}, "timeout": 2, "description": "Check tool availability"},
		"private": object{"argv": []string{"/bin/false"}, "timeout": 1},
	}); err != nil {
		t.Fatal(err)
	}
	doc := object{"workspace": root, "manifest": manifest, "checks": []string{"smoke"},
		"patches": object{"note": object{"path": "note.md", "preimage_sha256": commonfiles.Digest(original),
			"diff": "--- a/note.md\n+++ b/note.md\n@@ -1 +1 @@\n-before\n+after\n"}}}
	if err := commonfiles.CreateJSON(policy, doc); err != nil {
		t.Fatal(err)
	}
	const planPath = "docs/plans/fixture.md"
	if err := os.MkdirAll(filepath.Join(root, "docs", "plans"), 0700); err != nil {
		t.Fatal(err)
	}
	plan := "# Test\n- [X] T1 Setup\n- [ ] T2 Export\n  - Depends on: T1\n  - **Evidence:** smoke run\n```md\n- [ ] Example\n```\n"
	if err := os.WriteFile(filepath.Join(root, planPath), []byte(plan), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(root, "docs", "plans", "link.md")); err != nil {
		t.Fatal(err)
	}
	configPath, err := filepath.Abs("../../../../tests/fixtures/canonical-switch.json")
	if err != nil {
		t.Fatal(err)
	}
	code, output, stderr := runCLI(t, "", "install", "opencode", "--dry-run", "--destination", root,
		"--gateway", "http://127.0.0.1:11435/v1", "--config-file", configPath, "--mcp-policy", policy)
	if code != 0 {
		t.Fatalf("install dry run = %d, %s, %s", code, output, stderr)
	}
	config, err := jsondata.DecodeObject([]byte(output))
	if err != nil {
		t.Fatal(err)
	}
	expected := map[string][]string{
		"barret": {"qa_list", "qa_result", "plan_status"},
		"tifa":   {"qa_list", "qa_run", "qa_result"},
		"aerith": {"docs_preview", "docs_apply", "plan_status"},
	}
	for role, value := range jsondata.AsObject(config["agents"]) {
		agent := jsondata.AsObject(value)
		var allowed []string
		for _, value := range jsondata.AsArray(agent["permissions"]) {
			rule := jsondata.AsObject(value)
			if name, ok := strings.CutPrefix(jsondata.AsString(rule["action"]), "kizuna_"); ok {
				allowed = append(allowed, name)
				if rule["effect"] != "allow" || !strings.Contains(jsondata.AsString(agent["system"]), "Use kizuna_"+name+" ") {
					t.Fatalf("%s MCP permission and prompt disagree for %q", role, name)
				}
			}
		}
		if !slices.Equal(allowed, expected[role]) {
			t.Fatalf("%s MCP permissions = %v, want %v", role, allowed, expected[role])
		}
	}

	call := func(name string, arguments object) object {
		return object{"method": "tools/call", "params": object{"name": name, "arguments": arguments}}
	}
	session := func(requests ...object) []object {
		t.Helper()
		input := []string{`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}}}`}
		for i, request := range requests {
			request["jsonrpc"], request["id"] = "2.0", i+2
			raw, err := json.Marshal(request)
			if err != nil {
				t.Fatal(err)
			}
			input = append(input, string(raw))
		}
		code, output, stderr := runCLI(t, strings.Join(input, "\n"), "mcp", "--policy", policy)
		lines := strings.Split(strings.TrimSpace(output), "\n")
		if code != 0 || len(lines) != len(input) {
			t.Fatalf("MCP = %d, %s, %s", code, output, stderr)
		}
		results := make([]object, len(requests))
		for i, line := range lines[1:] {
			reply, err := jsondata.DecodeObject([]byte(line))
			results[i] = jsondata.AsObject(reply["result"])
			if err != nil || results[i] == nil {
				t.Fatalf("invalid MCP result %s: %v", line, err)
			}
		}
		return results
	}
	message := func(result object) string {
		t.Helper()
		content := jsondata.AsArray(result["content"])
		if len(content) != 1 {
			t.Fatalf("invalid tool content: %v", result)
		}
		return jsondata.AsString(jsondata.AsObject(content[0])["text"])
	}
	assertError := func(result object, expected string) {
		t.Helper()
		if result["isError"] != true || !strings.Contains(message(result), expected) {
			t.Fatalf("tool result = %v, want error %q", result, expected)
		}
	}
	results := session(object{"method": "tools/list"},
		call("qa_list", object{}),
		call("qa_list", object{"extra": "no"}),
		call("qa_run", object{"check": "private"}),
		call("qa_run", object{"check": "smoke"}),
		call("plan_status", object{"path": planPath}),
		call("plan_status", object{"path": "docs/plans/../../note.md"}),
		call("plan_status", object{"path": "docs/plans/link.md"}),
		call("docs_preview", object{"patch_id": "other"}),
		call("docs_preview", object{"patch_id": "note"}))
	var names []string
	for _, tool := range jsondata.AsArray(results[0]["tools"]) {
		names = append(names, jsondata.AsString(jsondata.AsObject(tool)["name"]))
	}
	if !slices.Equal(names, []string{"qa_list", "qa_run", "qa_result", "docs_preview", "docs_apply", "plan_status"}) {
		t.Fatalf("advertised tool names = %v", names)
	}
	if listed := message(results[1]); !strings.Contains(listed, "Check tool availability") || strings.Contains(listed, "private") {
		t.Fatalf("unexpected check list: %s", listed)
	}
	assertError(results[2], "invalid tool arguments")
	assertError(results[3], "check is not approved")
	evidence := message(results[4])
	run, err := jsondata.DecodeObject([]byte(evidence))
	runID := jsondata.AsString(run["run_id"])
	if err != nil || !strings.HasPrefix(runID, "run_") || run["started_at"] == nil ||
		run["finished_at"] == nil || run["worktree_before"] == nil || run["exit_code"] == nil {
		t.Fatalf("check result = %s, %v", evidence, err)
	}
	if gitInitErr == nil && run["ok"] == true {
		worktree := jsondata.AsObject(run["worktree_before"])
		if worktree["available"] != true || !strings.Contains(jsondata.AsString(worktree["git_status"]), "? note.md") {
			t.Fatalf("check result is missing the initial Git status: %v", worktree)
		}
	}
	status, err := jsondata.DecodeObject([]byte(message(results[5])))
	if err != nil || len(jsondata.AsArray(status["open_tasks"])) != 1 || len(jsondata.AsArray(status["completed_tasks"])) != 1 ||
		len(jsondata.AsArray(status["recorded_notes"])) != 2 || status["markdown"] != plan {
		t.Fatalf("plan status = %v, %v", status, err)
	}
	assertError(results[6], "without traversal")
	assertError(results[7], "symlinks are not allowed")
	assertError(results[8], "patch is not approved")
	if results[9]["isError"] != false || !strings.Contains(message(results[9]), "+after") {
		t.Fatalf("unexpected approved preview: %v", results[9])
	}
	if raw, err := os.ReadFile(target); err != nil || !bytes.Equal(raw, original) {
		t.Fatalf("preview changed the file: %q, %v", raw, err)
	}
	results = session(call("docs_apply", object{"patch_id": "note"}), call("docs_apply", object{"patch_id": "note"}))
	if results[0]["isError"] != false || !strings.Contains(message(results[0]), "APPLIED note.md") {
		t.Fatalf("approved patch was not applied: %v", results[0])
	}
	assertError(results[1], "stale preimage")
	raw, err := os.ReadFile(target)
	if err != nil || string(raw) != "after\n" {
		t.Fatalf("approved patch was not applied: %q, %v", raw, err)
	}
	results = session(call("qa_result", object{"run_id": runID}),
		call("qa_result", object{"run_id": "../other"}),
		call("docs_preview", object{"patch_id": "note"}))
	if results[0]["isError"] != false || message(results[0]) != evidence {
		t.Fatalf("could not recover the QA result after restart: %v", results[0])
	}
	assertError(results[1], "invalid run_id")
	assertError(results[2], "stale preimage")
}

func runCLI(t *testing.T, input string, args ...string) (int, string, string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	var output, stderr bytes.Buffer
	code := kizuna.RunCLI(ctx, args, strings.NewReader(input), &output, &stderr)
	return code, output.String(), stderr.String()
}
