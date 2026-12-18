package kizuna

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"
)

func (c cli) manual(args []string) error {
	f := c.flags("manual --config FILE --role ROLE --accept-manual-residency", "Run one request against a loopback OpenAI- or Anthropic-compatible endpoint.")
	path := f.String("config", "", "Absolute path to a manual inference configuration")
	role := f.String("role", "", "Manual inference role")
	accepted := f.Bool("accept-manual-residency", false, "Attest that the operator manages model residency and context")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if !*accepted || *path == "" || *role == "" {
		return usageError("--config, --role and --accept-manual-residency are required")
	}
	snapshot, err := snapshotConfig(*path)
	if err != nil {
		return err
	}
	doc, err := decodeObject(snapshot.raw)
	if err != nil {
		return err
	}
	entry := obj(obj(doc["roles"])[*role])
	if len(doc) != 1 || len(entry) != 5 || !fields(entry, "provider", "endpoint", "model", "max_context_tokens", "max_output_tokens") {
		return errors.New("invalid manual role configuration")
	}
	model := str(entry["model"])
	contextLimit, contextOK := integer(entry["max_context_tokens"])
	limit, limitOK := integer(entry["max_output_tokens"])
	provider := str(entry["provider"])
	if model == "" || model != strings.TrimSpace(model) || !contextOK || contextLimit < 1 || contextLimit > maxInput ||
		!limitOK || limit < 1 || limit > min(contextLimit, 32768) || provider != "openai" && provider != "anthropic" {
		return errors.New("invalid manual inference provider, model or token limits")
	}
	u, err := discoveryEndpoint(str(entry["endpoint"]), false)
	if err != nil {
		return err
	}
	raw, err := readLimited(c.in, maxInput)
	if err != nil {
		return err
	}
	input, err := decodeObject(raw)
	if err != nil {
		return err
	}
	if !fields(input, "messages", "tools") || len(arr(input["messages"])) == 0 {
		return errors.New("invalid manual request fields")
	}
	messages, tools, err := validateManual(input)
	if err != nil {
		return err
	}
	request := object{"model": model, "messages": messages, "max_tokens": limit, "stream": false}
	suffix := "/chat/completions"
	if len(tools) != 0 {
		request["tools"] = tools
	}
	if provider == "anthropic" {
		if err := manualAnthropicRequest(request, messages, tools); err != nil {
			return err
		}
		suffix = "/messages"
	}
	u.Path = strings.TrimRight(u.Path, "/") + suffix
	reply, err := manualRequest(c.ctx, u.String(), provider, request)
	if err != nil {
		return err
	}
	var message object
	if provider == "anthropic" {
		message, err = manualAnthropicReply(reply, model, tools)
	} else {
		message, err = normalizedReply(reply, model, tools)
	}
	if err != nil {
		return err
	}
	return writeJSON(c.out, object{"role": *role, "provider": provider, "model": model, "message": message,
		"residency_verified": false, "context_limit_tokens": contextLimit, "context_limit_verified": false,
		"output_limit_tokens": limit, "output_limit_verified": false,
		"warning": "Residency and limits are unverified; operator must enforce runtime context and lifecycle controls."})
}

func validateManual(input object) ([]any, []any, error) {
	tools := arr(input["tools"])
	if input["tools"] != nil && tools == nil {
		return nil, nil, invalidRequest
	}
	for _, v := range tools {
		t := obj(v)
		f := obj(t["function"])
		if t["type"] != "function" || str(f["name"]) == "" || obj(f["parameters"]) == nil ||
			!validText(get(f, "description", "")) {
			return nil, nil, invalidRequest
		}
	}
	messages, pending := arr(input["messages"]), map[string]bool{}
	for _, v := range messages {
		msg := obj(v)
		role, content := str(msg["role"]), msg["content"]
		if content != nil && !validText(content) || role != "assistant" && !validText(content) {
			return nil, nil, invalidRequest
		}
		calls := arr(get(msg, "tool_calls", []any{}))
		if calls == nil || len(calls) != 0 && role != "assistant" {
			return nil, nil, invalidRequest
		}
		switch role {
		case "tool":
			id := str(msg["tool_call_id"])
			if !pending[id] {
				return nil, nil, invalidRequest
			}
			delete(pending, id)
		case "system", "user", "assistant":
			if len(pending) != 0 {
				return nil, nil, invalidRequest
			}
			for _, v := range calls {
				id := str(obj(v)["id"])
				if !validToolCall(v) || pending[id] {
					return nil, nil, invalidRequest
				}
				pending[id] = true
			}
		default:
			return nil, nil, invalidRequest
		}
	}
	if len(pending) != 0 {
		return nil, nil, invalidRequest
	}
	return messages, tools, nil
}

func manualRequest(ctx context.Context, endpoint, provider string, payload object) (object, error) {
	raw, err := json.Marshal(payload)
	if err != nil || len(raw) > maxInput {
		return nil, errors.New("invalid or oversized request")
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(raw))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	if provider == "anthropic" {
		req.Header.Set("Anthropic-Version", "2023-06-01")
	}
	res, err := localHTTP.Do(req)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return nil, fmt.Errorf("upstream HTTP %d", res.StatusCode)
	}
	raw, err = readLimited(res.Body, maxInput)
	if err != nil {
		return nil, err
	}
	return decodeObject(raw)
}

func manualAnthropicRequest(out object, messages, tools []any) error {
	var converted []any
	var systems []string
	for _, v := range messages {
		msg := obj(v)
		role, content := str(msg["role"]), msg["content"]
		if role == "system" {
			if len(converted) != 0 {
				return errors.New("system messages must precede conversation")
			}
			systems = append(systems, str(content))
			continue
		}
		var blocks []any
		if role == "tool" {
			role = "user"
			blocks = append(blocks, object{"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": content})
		} else {
			if content != nil {
				blocks = append(blocks, object{"type": "text", "text": content})
			}
			for _, v := range arr(msg["tool_calls"]) {
				call := obj(v)
				f := obj(call["function"])
				args, err := decodeObject([]byte(str(f["arguments"])))
				if err != nil {
					return err
				}
				blocks = append(blocks, object{"type": "tool_use", "id": call["id"], "name": f["name"], "input": args})
			}
		}
		if len(blocks) == 0 {
			return errors.New("empty Anthropic message")
		}
		if len(converted) > 0 && obj(converted[len(converted)-1])["role"] == role {
			last := obj(converted[len(converted)-1])
			last["content"] = append(arr(last["content"]), blocks...)
		} else {
			converted = append(converted, object{"role": role, "content": blocks})
		}
	}
	if len(converted) == 0 {
		return errors.New("conversation required")
	}
	out["messages"] = converted
	if len(systems) != 0 {
		out["system"] = strings.Join(systems, "\n\n")
	}
	if len(tools) != 0 {
		list := []any{}
		for _, v := range tools {
			f := obj(obj(v)["function"])
			t := object{"name": f["name"], "input_schema": f["parameters"]}
			if value, ok := f["description"]; ok {
				t["description"] = value
			}
			list = append(list, t)
		}
		out["tools"] = list
	}
	return nil
}

func normalizedReply(reply object, model string, tools []any) (object, error) {
	_, calls, finish, err := parseCompletion(reply, model, tools)
	if err != nil {
		return nil, err
	}
	message := obj(obj(arr(reply["choices"])[0])["message"])
	return object{"role": "assistant", "content": message["content"], "tool_calls": calls, "finish_reason": finish}, nil
}

func manualAnthropicReply(reply object, model string, tools []any) (object, error) {
	reason := map[string]string{"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length", "stop_sequence": "stop"}[str(reply["stop_reason"])]
	if reply["model"] != model || reason == "" || len(arr(reply["content"])) == 0 {
		return nil, errors.New("invalid upstream Anthropic completion")
	}
	var text strings.Builder
	hasText := false
	calls := []any{}
	for _, v := range arr(reply["content"]) {
		block := obj(v)
		switch {
		case block["type"] == "text" && validText(block["text"]):
			hasText = true
			text.WriteString(str(block["text"]))
		case block["type"] == "tool_use" && obj(block["input"]) != nil:
			raw, err := json.Marshal(block["input"])
			if err != nil {
				return nil, err
			}
			calls = append(calls, toolCall(str(block["id"]), str(block["name"]), string(raw)))
		default:
			return nil, errors.New("unknown Anthropic content block")
		}
	}
	var content any
	if hasText {
		content = text.String()
	}
	message := object{"role": "assistant", "content": content, "tool_calls": calls}
	// Anthropic permits empty text blocks, so only validate the call/finish contract here.
	validated, err := validateResultCalls(calls, reason, tools)
	if err != nil {
		return nil, err
	}
	message["tool_calls"], message["finish_reason"] = validated, reason
	return message, nil
}
