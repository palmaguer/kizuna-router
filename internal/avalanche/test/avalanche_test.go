package avalanche_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/palmaguer/kizuna-router/internal/avalanche"
	"github.com/palmaguer/kizuna-router/internal/kizuna"
)

// Exercise OpenCode's real session and file tools with deterministic model replies.
// Each run has an empty data directory. Only the checkout survives the restart.
func TestAvalancheResume(t *testing.T) {
	if os.Getenv("KIZUNA_TEST_OPENCODE") != "1" {
		t.Skip("set KIZUNA_TEST_OPENCODE=1 to exercise the installed OpenCode CLI")
	}
	project := t.TempDir()
	const plan = "docs/plans/export.md"
	const pending = "- [ ] T1 CSV export implemented. Next: verify csv.txt contains row-8142."
	const planned = "- [ ] T1 CSV export. Next: design the output format."
	provider := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		payload, err := requestBody(r)
		if err != nil {
			t.Error(err)
			w.WriteHeader(400)
			return
		}
		if payload["model"] != "local" {
			if payload["model"] != "fixture-light:1" {
				t.Errorf("unexpected model %v", payload["model"])
			}
		}
		var history strings.Builder
		var results []string
		for _, raw := range arr(payload["messages"]) {
			message := obj(raw)
			content := str(message["content"])
			history.WriteString(content)
			if message["role"] == "tool" {
				results = append(results, content)
			}
		}
		has := func(s string) bool { return strings.Contains(history.String(), s) }
		delta, finish := object{"content": "OK"}, "stop"
		call := func(tool string, args object) {
			arguments, _ := json.Marshal(args)
			delta = object{"tool_calls": []object{{"index": 0, "id": uid("call_"), "type": "function", "function": object{"name": tool, "arguments": string(arguments)}}}}
			finish = "tool_calls"
		}
		if len(arr(payload["tools"])) > 0 {
			switch {
			case has("You are Barret"):
				switch {
				case len(results) == 0 && has("Save progress"):
					call("write", object{"path": plan, "content": planned})
				case len(results) == 1 && has("Save progress"):
					call("subagent", object{"agent": "red-xiii", "description": "Design CSV output", "prompt": "Choose the CSV row format"})
				case len(results) == 2 && has("Use one row"):
					call("subagent", object{"agent": "cloud", "description": "Write CSV output", "prompt": "Save row-8142 in csv.txt"})
				case len(results) == 3 && has("Saved CSV output"):
					call("edit", object{"path": plan, "oldString": planned, "newString": pending})
				case len(results) == 0:
					var advertised bool
					for _, raw := range arr(payload["tools"]) {
						name := str(obj(obj(raw)["function"])["name"])
						if strings.HasPrefix(name, "kizuna_kizuna_") {
							t.Errorf("OpenCode advertised a doubled MCP prefix: %s", name)
						}
						advertised = advertised || name == "kizuna_plan_status"
					}
					if !advertised {
						t.Error("OpenCode did not expose kizuna_plan_status to Barret")
					}
					call("kizuna_plan_status", object{"path": plan})
				case len(results) == 1 && strings.Contains(results[0], pending):
					call("subagent", object{"agent": "tifa", "description": "Check export file", "prompt": "Verify row-8142 in csv.txt"})
				case len(results) == 2 && has("Verified row-8142"):
					call("subagent", object{"agent": "aerith", "description": "Document verified export", "prompt": "Update docs/csv.md and close T1 in " + plan})
				}
			case has("You are Red XIII"):
				delta = object{"content": "Use one row"}
			case has("You are Cloud"):
				if len(results) == 0 {
					call("write", object{"path": "csv.txt", "content": "row-8142"})
				} else {
					delta = object{"content": "Saved CSV output"}
				}
			case has("You are Tifa"):
				if len(results) == 0 {
					call("read", object{"path": "csv.txt"})
				} else if strings.Contains(results[0], "row-8142") {
					delta = object{"content": "Verified row-8142"}
				}
			case has("You are Aerith"):
				switch len(results) {
				case 0:
					call("read", object{"path": plan})
				case 1:
					call("write", object{"path": "docs/csv.md", "content": "CSV export"})
				case 2:
					call("edit", object{"path": plan, "oldString": pending, "newString": "- [x] T1 CSV export verified."})
				}
			}
		}
		chunk := object{"id": uid("chatcmpl-"), "object": "chat.completion.chunk", "created": time.Now().Unix(), "model": payload["model"]}
		chunk["choices"] = []object{{"index": 0, "delta": delta, "finish_reason": nil}}
		_ = sse(w, "", chunk)
		chunk["choices"] = []object{{"index": 0, "delta": object{}, "finish_reason": finish}}
		_ = sse(w, "", chunk)
		_ = sse(w, "", "[DONE]")
	}))
	defer provider.Close()
	run := func(config object, message string) {
		t.Helper()
		data, err := json.Marshal(config)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(project, "opencode.json"), data, 0600); err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, "opencode", "run", "--standalone", "--format", "json", message)
		cmd.Dir = project
		cmd.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + t.TempDir(), "OPENCODE_DISABLE_MODELS_FETCH=true", "OPENCODE_DISABLE_AUTOUPDATE=true"}
		for _, key := range []string{"CONFIG", "DATA", "CACHE", "STATE"} {
			cmd.Env = append(cmd.Env, "XDG_"+key+"_HOME="+t.TempDir())
		}
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%v: %s", err, out)
		}
	}
	check := func(path, want string) {
		t.Helper()
		raw, err := os.ReadFile(filepath.Join(project, path))
		if err != nil || strings.TrimSpace(string(raw)) != want {
			t.Fatalf("%s: %q, %v", path, raw, err)
		}
	}
	direct, err := decodeObject(avalanche.Config)
	if err != nil {
		t.Fatal(err)
	}
	direct["model"] = "fixture/local"
	direct["provider"] = object{"fixture": object{"npm": "@ai-sdk/openai-compatible", "name": "Fixture", "options": object{"baseURL": provider.URL + "/v1", "apiKey": "test"}, "models": object{"local": object{"name": "Local"}}}}
	run(direct, "Save progress in "+plan)
	check(plan, pending)
	check("csv.txt", "row-8142")
	operator := t.TempDir()
	manifest := filepath.Join(operator, "manifest.json")
	if err := writeFixture(manifest, object{}); err != nil {
		t.Fatal(err)
	}
	policy := filepath.Join(operator, "policy.json")
	if err := writeFixture(policy, object{"workspace": project, "manifest": manifest, "checks": []string{}, "patches": object{}}); err != nil {
		t.Fatal(err)
	}
	configPath, err := filepath.Abs("../../../tests/fixtures/canonical-switch.json")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(project, "opencode.json")); err != nil {
		t.Fatal(err)
	}
	var output, stderr bytes.Buffer
	code := kizuna.RunCLI(context.Background(), []string{"install", "opencode", "--destination", project, "--gateway", provider.URL + "/v1", "--config-file", configPath, "--mcp-policy", policy}, strings.NewReader(""), &output, &stderr)
	if code != 0 {
		t.Fatalf("install returned %d: %s", code, stderr.String())
	}
	raw, err := os.ReadFile(filepath.Join(project, "opencode.json"))
	if err != nil {
		t.Fatal(err)
	}
	managed, err := decodeObject(raw)
	if err != nil {
		t.Fatal(err)
	}
	// The installer records the test binary; use a real CLI for the MCP bridge.
	binary := filepath.Join(operator, "kizuna")
	cmd := exec.Command("go", "build", "-o", binary, "../../../cmd/kizuna")
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build Kizuna MCP bridge: %v\n%s", err, output)
	}
	obj(obj(managed["mcp"])["kizuna"])["command"] = []string{binary, "mcp", "--policy", policy}
	models := obj(obj(obj(managed["provider"])["kizuna"])["models"])
	for _, model := range models {
		obj(obj(model)["limit"])["context"] = 32768
	}
	run(managed, "Resume "+plan)
	check(plan, "- [x] T1 CSV export verified.")
	check("docs/csv.md", "CSV export")
}

func TestAvalancheBackgroundContractAndPlanPermissions(t *testing.T) {
	config, err := decodeObject(avalanche.Config)
	if err != nil {
		t.Fatal(err)
	}
	agents := obj(config["agents"])
	prompt := str(obj(agents["barret"])["system"])
	for _, phrase := range []string{"<background-result", "end your turn", "not a completed report", "never mark"} {
		if !strings.Contains(prompt, phrase) {
			t.Errorf("Barret prompt missing %q", phrase)
		}
	}
	found := false
	for _, raw := range arr(obj(agents["aerith"])["permissions"]) {
		rule := obj(raw)
		if rule["action"] == "edit" && rule["resource"] == "docs/plans/*.md" && rule["effect"] == "allow" {
			found = true
		}
	}
	if !found {
		t.Error("Aerith cannot explicitly edit plan files")
	}
}

type object = map[string]any

func obj(v any) object { m, _ := v.(map[string]any); return m }
func arr(v any) []any  { a, _ := v.([]any); return a }
func str(v any) string { s, _ := v.(string); return s }
func decodeObject(b []byte) (object, error) {
	var v object
	err := json.Unmarshal(b, &v)
	return v, err
}
func requestBody(r *http.Request) (object, error) {
	b, err := io.ReadAll(r.Body)
	if err != nil {
		return nil, err
	}
	return decodeObject(b)
}

var counter atomic.Uint64

func uid(prefix string) string { return fmt.Sprintf("%s%d", prefix, counter.Add(1)) }
func sse(w http.ResponseWriter, event string, value any) error {
	var data []byte
	switch v := value.(type) {
	case string:
		data = []byte(v)
	default:
		var err error
		data, err = json.Marshal(v)
		if err != nil {
			return err
		}
	}
	if event != "" {
		if _, err := fmt.Fprintf(w, "event: %s\n", event); err != nil {
			return err
		}
	}
	_, err := fmt.Fprintf(w, "data: %s\n\n", data)
	if f, ok := w.(http.Flusher); ok {
		f.Flush()
	}
	return err
}

func writeFixture(path string, value object) error {
	raw, err := json.Marshal(value)
	if err != nil {
		return err
	}
	return os.WriteFile(path, raw, 0600)
}
