package kizuna

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"os"
	"strings"
	"time"
	"unicode/utf16"
)

type resident struct {
	Identity string
	Context  int
	Instance string
}

type backend struct {
	origin string
	kind   string
	token  string
}

type completion struct {
	reply  object
	calls  []any
	deltas []object
	finish string
}

var localHTTP = &http.Client{
	Transport: &http.Transport{DisableKeepAlives: true},
	CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	},
}

func (b backend) identityKind() string {
	if b.kind == "lmstudio" {
		return "inventory_fingerprint"
	}
	return "digest"
}

func backendFor(s settings) backend { return backend{origin: s.Endpoint, kind: s.Kind} }

func (b backend) request(ctx context.Context, path string, payload object) (*http.Response, error) {
	method := http.MethodGet
	var body io.Reader
	if payload != nil {
		method = http.MethodPost
		raw, err := json.Marshal(payload)
		if err != nil {
			return nil, err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, b.origin+path, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	if payload != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if b.kind == "lmstudio" {
		token := b.token
		if token == "" {
			token = os.Getenv("LM_API_TOKEN")
		}
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
	}
	res, err := localHTTP.Do(req)
	if err != nil {
		return nil, err
	}
	if res.StatusCode != http.StatusOK {
		res.Body.Close()
		return nil, fmt.Errorf("upstream HTTP %d at %s", res.StatusCode, path)
	}
	return res, nil
}

func (b backend) requestJSON(ctx context.Context, path string, payload object) (object, error) {
	timeout := 5 * time.Second
	if payload != nil {
		timeout = 10 * time.Minute
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	res, err := b.request(ctx, path, payload)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	raw, err := readLimited(res.Body, maxReply)
	if err != nil {
		return nil, err
	}
	m, err := decodeObject(raw)
	if _, bad := m["error"]; err != nil || bad {
		return nil, fmt.Errorf("invalid upstream JSON at %s", path)
	}
	return m, nil
}

func (b backend) tags(ctx context.Context) (map[string]string, error) {
	result := map[string]string{}
	if b.kind == "lmstudio" {
		inventory, err := b.lmInventory(ctx)
		if err != nil {
			return nil, err
		}
		for tag, entry := range inventory {
			if entry["type"] == "llm" {
				result[tag] = lmIdentity(entry)
			}
		}
		return result, nil
	}
	rows, err := b.ollamaInventory(ctx, false)
	for tag, row := range rows {
		result[tag] = row.Identity
	}
	return result, err
}

func (b backend) loaded(ctx context.Context) (map[string]resident, error) {
	if b.kind == "lmstudio" {
		rows, err := b.lmInventory(ctx)
		if err != nil {
			return nil, err
		}
		result, ids := map[string]resident{}, map[string]bool{}
		for tag, row := range rows {
			instances := arr(row["loaded_instances"])
			if len(instances) == 0 {
				continue
			}
			entry := obj(instances[0])
			id := str(entry["id"])
			n, ok := integer(obj(entry["config"])["context_length"])
			if len(instances) != 1 || id == "" || ids[id] || !ok || n <= 0 {
				return nil, fmt.Errorf("%s: invalid or ambiguous LM Studio instance", tag)
			}
			ids[id] = true
			result[tag] = resident{lmIdentity(row), n, id}
		}
		return result, nil
	}
	return b.ollamaInventory(ctx, true)
}

// lmResidentModel resolves only the requested model. Other models can have
// several instances, but the selected instance ID must uniquely identify it.
func (b backend) lmResidentModel(ctx context.Context, tag string) (resident, error) {
	rows, err := b.lmInventory(ctx)
	if err != nil {
		return resident{}, err
	}
	row := rows[tag]
	instances := arr(row["loaded_instances"])
	if len(instances) == 0 || row["type"] != "llm" {
		return resident{}, nil
	}
	if len(instances) != 1 {
		return resident{}, errors.New("requested model has multiple loaded instances")
	}
	entry := obj(instances[0])
	id := str(entry["id"])
	size, valid := integer(obj(entry["config"])["context_length"])
	if id == "" || !valid || size <= 0 {
		return resident{}, errors.New("invalid LM Studio instance ID or context")
	}
	for other, row := range rows {
		if other == tag {
			continue
		}
		for _, item := range arr(row["loaded_instances"]) {
			if str(obj(item)["id"]) == id {
				return resident{}, errors.New("LM Studio instance ID is ambiguous")
			}
		}
	}
	return resident{lmIdentity(row), size, id}, nil
}

func (b backend) ollamaInventory(ctx context.Context, loaded bool) (map[string]resident, error) {
	path := "/api/tags"
	if loaded {
		path = "/api/ps"
	}
	m, err := b.requestJSON(ctx, path, nil)
	if err != nil {
		return nil, err
	}
	rows := arr(m["models"])
	if rows == nil {
		return nil, fmt.Errorf("%s: missing model list", path)
	}
	result := map[string]resident{}
	for _, v := range rows {
		row := obj(v)
		tag, digest := str(row["model"]), str(row["digest"])
		n, ok := integer(row["context_length"])
		if tag == "" || digest == "" || result[tag].Identity != "" || loaded && !ok {
			return nil, fmt.Errorf("%s: missing or ambiguous model identity/context", path)
		}
		result[tag] = resident{digest, n, ""}
	}
	return result, nil
}

func (b backend) lmInventory(ctx context.Context) (map[string]object, error) {
	m, err := b.requestJSON(ctx, "/api/v1/models", nil)
	if err != nil {
		return nil, err
	}
	rows := arr(m["models"])
	if rows == nil {
		return nil, errors.New("LM Studio did not return a model inventory")
	}
	result := map[string]object{}
	for _, v := range rows {
		row := obj(v)
		tag := str(row["key"])
		if tag == "" || result[tag] != nil || arr(row["loaded_instances"]) == nil {
			return nil, errors.New("invalid or ambiguous LM Studio inventory")
		}
		result[tag] = row
	}
	return result, nil
}

func lmIdentity(row object) string {
	// Keep fingerprints stable for the same inventory metadata across runtimes.
	metadata := object{}
	for _, key := range []string{"architecture", "format", "key", "quantization", "size_bytes", "type"} {
		metadata[key] = row[key]
	}
	var raw strings.Builder
	encoder := json.NewEncoder(&raw)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(metadata)
	var out strings.Builder
	inString, escaped := false, false
	for _, ch := range strings.TrimSuffix(raw.String(), "\n") {
		switch {
		case ch == '"' && !escaped:
			inString = !inString
			out.WriteRune(ch)
		case ch > 0xFFFF:
			a, b := utf16.EncodeRune(ch)
			fmt.Fprintf(&out, "\\u%04x\\u%04x", a, b)
		case ch >= 0x7F:
			fmt.Fprintf(&out, "\\u%04x", ch)
		default:
			out.WriteRune(ch)
			if !inString && (ch == ':' || ch == ',') {
				out.WriteByte(' ')
			}
		}
		escaped = !escaped && inString && ch == '\\'
	}
	return fmt.Sprintf("%x", sha256.Sum256([]byte(out.String())))
}

func (b backend) setResident(ctx context.Context, m model, load bool) error {
	if b.kind == "ollama" {
		payload := object{"model": m.Tag, "prompt": "", "stream": false, "keep_alive": 0}
		if load {
			payload["keep_alive"] = "30m"
			payload["options"] = object{"num_ctx": m.Context}
		}
		reply, err := b.requestJSON(ctx, "/api/generate", payload)
		if err != nil {
			return err
		}
		return checkReply(m, reply)
	}
	if load {
		reply, err := b.requestJSON(ctx, "/api/v1/models/load", object{"model": m.Tag, "context_length": m.Context})
		if err != nil {
			return err
		}
		loaded, err := b.loaded(ctx)
		if err != nil {
			return err
		}
		id := loaded[m.Tag].Instance
		if reply["status"] != "loaded" || id == "" || reply["instance_id"] != id {
			return fmt.Errorf("%s: LM Studio load could not be verified", m.Tag)
		}
		return nil
	}
	loaded, err := b.loaded(ctx)
	if err != nil {
		return err
	}
	id := loaded[m.Tag].Instance
	if id == "" {
		return fmt.Errorf("%s: LM Studio instance is no longer resident", m.Tag)
	}
	reply, err := b.requestJSON(ctx, "/api/v1/models/unload", object{"instance_id": id})
	if err == nil && reply["instance_id"] != id {
		err = fmt.Errorf("%s: LM Studio unload could not be verified", m.Tag)
	}
	return err
}

func checkReply(m model, reply object) error {
	if reply["model"] != m.Tag || reply["done"] != true {
		return fmt.Errorf("%s: upstream model or completion could not be verified", m.Tag)
	}
	return nil
}

func nativeMessages(messages []any) ([]any, error) {
	names := map[string]string{}
	out := make([]any, 0, len(messages))
	for _, value := range messages {
		m := maps.Clone(obj(value))
		if calls := arr(m["tool_calls"]); calls != nil {
			translated := make([]any, 0, len(calls))
			for _, v := range calls {
				call := obj(v)
				f := obj(call["function"])
				args, err := decodeObject([]byte(str(f["arguments"])))
				if err != nil {
					return nil, err
				}
				names[str(call["id"])] = str(f["name"])
				translated = append(translated, object{"function": object{"name": f["name"], "arguments": args}})
			}
			m["tool_calls"] = translated
		}
		if m["role"] == "tool" {
			id := str(m["tool_call_id"])
			m["tool_name"] = names[id]
			delete(m, "tool_call_id")
		}
		out = append(out, m)
	}
	return out, nil
}

func ollamaMessage(reply object) (object, []any, error) {
	message := obj(reply["message"])
	content, ok := message["content"].(string)
	if message["role"] != "assistant" || !ok {
		return nil, nil, errors.New("invalid upstream message")
	}
	rawCalls, present := message["tool_calls"]
	if present && arr(rawCalls) == nil {
		return nil, nil, errors.New("invalid tool calls")
	}
	calls := []any{}
	for _, v := range arr(rawCalls) {
		f := obj(obj(v)["function"])
		if str(f["name"]) == "" || obj(f["arguments"]) == nil {
			return nil, nil, errors.New("invalid tool call")
		}
		args, err := json.Marshal(f["arguments"])
		if err != nil {
			return nil, nil, err
		}
		calls = append(calls, object{"id": uid("call_"), "type": "function", "function": object{"name": f["name"], "arguments": string(args)}})
	}
	return object{"role": "assistant", "content": content}, calls, nil
}

func validToolCall(v any) bool {
	call := obj(v)
	f := obj(call["function"])
	if call["type"] != "function" || str(call["id"]) == "" || str(f["name"]) == "" {
		return false
	}
	_, err := decodeObject([]byte(str(f["arguments"])))
	return err == nil
}

func parseCompletion(raw object, id string, tools []any) (string, []any, string, error) {
	fail := errors.New("invalid upstream completion")
	choices := arr(raw["choices"])
	if raw["model"] != id || len(choices) != 1 {
		return "", nil, "", fail
	}
	choice := obj(choices[0])
	msg := obj(choice["message"])
	why := str(choice["finish_reason"])
	if msg["role"] != "assistant" || (why != "stop" && why != "length" && why != "tool_calls" && why != "content_filter") {
		return "", nil, "", fail
	}
	content := msg["content"]
	if content != nil && !validText(content) {
		return "", nil, "", fail
	}
	calls := arr(get(msg, "tool_calls", []any{}))
	if calls == nil || str(content) == "" && len(calls) == 0 {
		return "", nil, "", fail
	}
	calls, err := validateResultCalls(calls, why, tools)
	return str(content), calls, why, err
}

func validateResultCalls(calls []any, reason string, tools []any) ([]any, error) {
	fail := errors.New("invalid upstream tool calls")
	if (reason == "tool_calls") != (len(calls) > 0) {
		return nil, fail
	}
	allowed, seen := map[string]bool{}, map[string]bool{}
	for _, tool := range tools {
		allowed[str(obj(obj(tool)["function"])["name"])] = true
	}
	validated := make([]any, 0, len(calls))
	for _, v := range calls {
		call := obj(v)
		f := obj(call["function"])
		id, name := str(call["id"]), str(f["name"])
		if !validToolCall(v) || seen[id] || !allowed[name] {
			return nil, fail
		}
		seen[id] = true
		validated = append(validated, toolCall(id, name, str(f["arguments"])))
	}
	return validated, nil
}

func finishOllama(reply object, calls bool) (string, error) {
	switch reply["done_reason"] {
	case nil, "", "stop":
		if calls {
			return "tool_calls", nil
		}
		return "stop", nil
	case "length":
		return "length", nil
	default:
		return "", errors.New("unknown finish reason")
	}
}

func (b backend) complete(ctx context.Context, m model, messages, tools []any, limit int, stream, rawChat, noThink bool) (completion, error) {
	var c completion
	if b.kind == "lmstudio" {
		before, err := b.loaded(ctx)
		if err != nil {
			return c, err
		}
		instance := before[m.Tag]
		if instance.Instance == "" || instance.Context != m.Context {
			return c, fmt.Errorf("%s: LM Studio instance missing or context differs", m.Tag)
		}
		result, err := b.completeLMStudio(ctx, instance, m, messages, tools, limit, stream)
		if err != nil {
			return c, err
		}
		after, err := b.loaded(ctx)
		if err != nil {
			return c, err
		}
		if !maps.Equal(before, after) {
			return c, errors.New("LM Studio resident instances changed during inference")
		}
		return result, nil
	}
	native, err := nativeMessages(messages)
	if err != nil {
		return c, err
	}
	options := object{"num_ctx": m.Context}
	if limit > 0 {
		options["num_predict"] = limit
	}
	payload := object{"model": m.Tag, "messages": native, "stream": stream, "keep_alive": "30m", "options": options}
	if len(tools) > 0 {
		payload["tools"] = tools
	}
	if noThink {
		payload["think"] = false
	}
	if stream {
		return b.ollamaStream(ctx, m, payload)
	}
	c.reply, err = b.requestJSON(ctx, "/api/chat", payload)
	if err != nil {
		return c, err
	}
	if err := checkReply(m, c.reply); err != nil || rawChat {
		return c, err
	}
	_, c.calls, err = ollamaMessage(c.reply)
	if err == nil {
		c.finish, err = finishOllama(c.reply, len(c.calls) != 0)
	}
	return c, err
}

func (b backend) completeLMStudio(ctx context.Context, instance resident, m model, messages, tools []any, limit int, stream bool) (completion, error) {
	var c completion
	payload := object{"model": instance.Instance, "messages": messages, "stream": false}
	if limit > 0 {
		payload["max_tokens"] = limit
	}
	if len(tools) > 0 {
		payload["tools"] = tools
	}
	reply, err := b.requestJSON(ctx, "/v1/chat/completions", payload)
	if err != nil {
		return c, err
	}
	content, calls, why, err := parseCompletion(reply, instance.Instance, tools)
	if err != nil || why == "content_filter" {
		return c, errors.New("invalid or filtered LM Studio completion")
	}
	usage := obj(reply["usage"])
	c.reply = object{"model": m.Tag, "done": true, "done_reason": why,
		"message":           object{"role": "assistant", "content": content},
		"prompt_eval_count": usage["prompt_tokens"], "eval_count": usage["completion_tokens"]}
	c.calls, c.finish = calls, why
	if stream {
		c.appendDeltas(content, calls, 0)
	}
	return c, nil
}

func (c *completion) appendDeltas(content string, calls []any, index int) {
	if content != "" {
		c.deltas = append(c.deltas, object{"content": content})
	}
	for _, v := range calls {
		call := maps.Clone(obj(v))
		call["index"] = index
		c.deltas = append(c.deltas, object{"tool_calls": []any{call}})
		index++
	}
}

func (b backend) ollamaStream(ctx context.Context, m model, payload object) (completion, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	var c completion
	res, err := b.request(ctx, "/api/chat", payload)
	if err != nil {
		return c, err
	}
	defer res.Body.Close()
	input := bufio.NewReader(io.LimitReader(res.Body, maxReply+1))
	total, index := 0, 0
	for {
		line, err := input.ReadBytes('\n')
		total += len(line)
		if err != nil || total > maxReply {
			return c, errors.New("incomplete upstream stream")
		}
		event, err := decodeObject(line)
		done, ok := event["done"].(bool)
		if err != nil || !ok || event["model"] != m.Tag {
			return c, errors.New("invalid upstream event")
		}
		message, calls, err := ollamaMessage(event)
		if err != nil {
			return c, err
		}
		c.appendDeltas(str(message["content"]), calls, index)
		index += len(calls)
		if done {
			c.reply = event
			c.finish, err = finishOllama(event, index > 0)
			return c, err
		}
	}
}
