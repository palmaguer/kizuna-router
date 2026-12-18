package kizuna

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"strings"
	"sync/atomic"
	"time"
)

const bridgeLimit = 2 << 20

var invalidRequest = errors.New("unsupported or invalid request")
var unavailableUpstream = errors.New("requested model and configured fallback are unavailable")

type translation struct {
	request    object
	namespaces map[string][2]string
	custom     map[string]bool
}

type bridge struct {
	kind      string
	upstream  string
	compat    bool
	token     string
	inUse     atomic.Bool
	uncertain atomic.Bool
}

func newBridge(kind, upstream string, compat bool) *bridge {
	return &bridge{kind: kind, upstream: upstream, compat: compat}
}

func (b *bridge) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Connection", "close")
	if !validRouteToken(r, b.token) {
		http.Error(w, "invalid bridge credential", http.StatusUnauthorized)
		return
	}
	if !b.inUse.CompareAndSwap(false, true) {
		w.WriteHeader(http.StatusServiceUnavailable)
		return
	}
	defer b.inUse.Store(false)
	if b.uncertain.Load() {
		w.WriteHeader(http.StatusServiceUnavailable)
		return
	}
	limit := int64(bridgeLimit)
	wire := r.URL.RequestURI() == "/v1/responses"
	if b.kind == "anthropic" {
		limit, wire = maxInput, anthropicWire(r, b.compat)
	}
	if !wire || r.Method != "POST" || len(r.TransferEncoding) != 0 || r.ContentLength <= 0 || r.ContentLength > limit {
		http.Error(w, invalidRequest.Error(), 400)
		return
	}
	raw, err := readLimited(r.Body, limit)
	if err != nil {
		http.Error(w, invalidRequest.Error(), 400)
		return
	}
	doc, err := decodeObject(raw)
	if err != nil {
		http.Error(w, invalidRequest.Error(), 400)
		return
	}
	var t translation
	if b.kind == "anthropic" {
		t.request, err = translateAnthropic(doc, b.compat)
	} else {
		t, err = translateResponses(doc)
	}
	if err != nil {
		http.Error(w, invalidRequest.Error(), 400)
		return
	}
	text, calls, fallback, err := b.gatewayReply(r.Context(), t.request)
	if errors.Is(err, unavailableUpstream) {
		http.Error(w, err.Error(), 424)
		return
	}
	if err == nil && b.kind == "anthropic" && text != "" && len(calls) > 0 {
		err = errors.New("ambiguous text and tool ordering")
	}
	for _, call := range calls {
		f := obj(call["function"])
		if t.custom[str(f["name"])] {
			args, decodeErr := decodeObject([]byte(str(f["arguments"])))
			if decodeErr != nil || len(args) != 1 || !validPatch(str(args["input"])) {
				err = errors.New("invalid custom call arguments")
				break
			}
		}
	}
	if err != nil {
		b.uncertain.Store(true)
		http.Error(w, "gateway failed or returned invalid stream", 502)
		return
	}
	if fallback != "" {
		w.Header().Set(fallbackHeader, fallback)
	}
	if b.kind == "anthropic" {
		if b.compat {
			w.Header().Set("Warning", `299 kizuna "Caching disabled; usage counters are synthetic zeros, not token accounting"`)
			w.Header().Set("X-Kizuna-Compatibility", "claude-code-no-cache; usage=unavailable")
		}
		emitAnthropic(w, str(t.request["model"]), text, calls)
	} else {
		emitResponses(w, t, text, calls)
	}
}

func (b *bridge) gatewayReply(ctx context.Context, payload object) (string, []object, string, error) {
	ctx, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	raw, err := json.Marshal(payload)
	if err != nil {
		return "", nil, "", err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, b.upstream+"/chat/completions", bytes.NewReader(raw))
	if err != nil {
		return "", nil, "", err
	}
	req.Header.Set("Content-Type", "application/json")
	if b.token != "" {
		req.Header.Set("Authorization", "Bearer "+b.token)
	}
	res, err := localHTTP.Do(req)
	if err != nil {
		return "", nil, "", err
	}
	defer res.Body.Close()
	if res.StatusCode == 424 {
		if raw, err := readLimited(res.Body, maxInput); err == nil {
			if doc, err := decodeObject(raw); err == nil {
				failure := obj(doc["error"])
				if failure["code"] == "routes_unavailable" {
					return "", nil, "", fmt.Errorf("%w: %s", unavailableUpstream, str(failure["message"]))
				}
			}
		}
		return "", nil, "", unavailableUpstream
	}
	media, _, _ := mime.ParseMediaType(res.Header.Get("Content-Type"))
	if res.StatusCode != 200 || media != "text/event-stream" {
		return "", nil, "", errors.New("gateway rejected the request")
	}
	fallback := res.Header.Get(fallbackHeader)
	for _, ch := range fallback {
		if ch < 33 || ch > 126 {
			return "", nil, "", errors.New("invalid fallback header")
		}
	}
	var content strings.Builder
	allowed, seen := map[string]bool{}, map[string]bool{}
	for _, tool := range arr(payload["tools"]) {
		allowed[str(obj(obj(tool)["function"])["name"])] = true
	}
	input := bufio.NewReader(io.LimitReader(res.Body, bridgeLimit+1))
	var calls []object
	finish, total := "", 0
	bad := errors.New("invalid or incomplete gateway stream")
	for {
		line, err := input.ReadString('\n')
		total += len(line)
		if err != nil || total > bridgeLimit {
			return "", nil, "", bad
		}
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		data, ok := strings.CutPrefix(line, "data: ")
		if !ok {
			return "", nil, "", bad
		}
		if data == "[DONE]" {
			if finish == "" || (finish == "tool_calls") != (len(calls) != 0) {
				return "", nil, "", bad
			}
			return content.String(), calls, fallback, nil
		}
		chunk, err := decodeObject([]byte(data))
		choices := arr(chunk["choices"])
		if err != nil || !fields(chunk, "id", "object", "created", "model", "choices", "system_fingerprint") ||
			chunk["object"] != "chat.completion.chunk" || chunk["model"] != payload["model"] || len(choices) != 1 || finish != "" {
			return "", nil, "", bad
		}
		choice := obj(choices[0])
		index, valid := integer(choice["index"])
		delta := obj(choice["delta"])
		if len(choice) != 3 || !valid || index != 0 || !fields(delta, "role", "content", "tool_calls") || get(delta, "role", "assistant") != "assistant" {
			return "", nil, "", bad
		}
		if v, ok := delta["content"]; ok {
			if !validText(v) {
				return "", nil, "", bad
			}
			content.WriteString(str(v))
		}
		if v, present := delta["tool_calls"]; present {
			if arr(v) == nil {
				return "", nil, "", bad
			}
			for _, v := range arr(v) {
				call := obj(v)
				id := str(call["id"])
				name := str(obj(call["function"])["name"])
				index, ok := integer(call["index"])
				if !validToolCall(call) || !ok || index != len(calls) || len(call) != 4 ||
					len(obj(call["function"])) != 2 || !allowed[name] || seen[id] {
					return "", nil, "", bad
				}
				seen[id] = true
				calls = append(calls, call)
			}
		}
		v, present := choice["finish_reason"]
		if !present || v != nil && v != "stop" && v != "tool_calls" {
			return "", nil, "", bad
		}
		finish = str(v)
	}
}

func (c cli) bridgeCommand(kind string, args []string) error {
	f := c.flags(kind+" --gateway URL --port PORT [options]", "Translate agent requests through a guarded Kizuna gateway on loopback.")
	gateway := f.String("gateway", "", "Numeric IPv4 loopback gateway URL ending in /v1")
	port := f.Int("port", -1, "Loopback listening port")
	var compat bool
	if kind == "anthropic" {
		f.BoolVar(&compat, "claude-code-no-cache", false, "Enable Claude Code compatibility without prompt caching")
	}
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	base, err := clientURL(*gateway, "/v1", true)
	if err != nil {
		return err
	}
	if *port < 0 || *port > 65535 {
		return usageError("--port is required")
	}
	server, _, done, err := startLocalServer(newBridge(kind, base, compat), *port)
	if err != nil {
		return err
	}
	defer server.Close()
	select {
	case <-c.ctx.Done():
		return nil
	case err := <-done:
		return err
	}
}

func get(m object, key string, fallback any) any {
	if x, ok := m[key]; ok {
		return x
	}
	return fallback
}

func toolCall(id, name, args string) object {
	return object{"id": id, "type": "function", "function": object{"name": name, "arguments": args}}
}
