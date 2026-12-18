package kizuna

import (
	"encoding/json"
	"net/http"
	"slices"
	"strings"
)

func anthropicWire(r *http.Request, compat bool) bool {
	path, headers := r.URL.RequestURI(), r.Header.Values("Anthropic-Beta")
	if !compat {
		return path == "/v1/messages" && len(headers) == 0
	}
	if (path != "/v1/messages" && path != "/v1/messages?beta=true") || len(headers) > 1 {
		return false
	}
	if len(headers) == 0 {
		return true
	}
	seen := map[string]bool{}
	for _, token := range strings.Split(headers[0], ",") {
		token = strings.TrimSpace(token)
		if seen[token] || !slices.Contains([]string{"claude-code-20250219", "interleaved-thinking-2025-05-14", "effort-2025-11-24"}, token) {
			return false
		}
		seen[token] = true
	}
	return true
}

func permittedCache(m object, compat bool) bool {
	v, present := m["cache_control"]
	if !present {
		return true
	}
	cache := obj(v)
	return compat && len(cache) == 1 && cache["type"] == "ephemeral"
}

func anthropicText(block object, compat bool) bool {
	return fields(block, "type", "text", "cache_control") && block["type"] == "text" &&
		validText(block["text"]) && permittedCache(block, compat)
}

func translateAnthropic(payload object, compat bool) (object, error) {
	if !fields(payload, "model", "max_tokens", "stream", "messages", "system", "tools", "metadata") {
		return nil, invalidRequest
	}
	if v, present := payload["metadata"]; present {
		meta := obj(v)
		if !compat || len(meta) != 1 || !validText(meta["user_id"]) || len(str(meta["user_id"])) > 4096 {
			return nil, invalidRequest
		}
	}
	limit, ok := integer(payload["max_tokens"])
	source := arr(payload["messages"])
	if !ok || limit <= 0 || limit > 131072 || str(payload["model"]) == "" || payload["stream"] != true || len(source) == 0 {
		return nil, invalidRequest
	}
	tools, names := []any{}, map[string]bool{}
	if v, present := payload["tools"]; present {
		if arr(v) == nil {
			return nil, invalidRequest
		}
		for _, v := range arr(v) {
			t := obj(v)
			name := str(t["name"])
			if !fields(t, "name", "description", "input_schema") || name == "" || names[name] || obj(t["input_schema"]) == nil {
				return nil, invalidRequest
			}
			f := object{"name": name, "parameters": t["input_schema"]}
			if v, ok := t["description"]; ok {
				if !validText(v) {
					return nil, invalidRequest
				}
				f["description"] = v
			}
			names[name] = true
			tools = append(tools, object{"type": "function", "function": f})
		}
	}
	messages := []any{}
	if system := payload["system"]; system != nil {
		if parts := arr(system); parts != nil {
			var text strings.Builder
			for _, v := range parts {
				block := obj(v)
				if !anthropicText(block, compat) {
					return nil, invalidRequest
				}
				text.WriteString(str(block["text"]))
			}
			system = text.String()
		}
		if !validText(system) {
			return nil, invalidRequest
		}
		messages = append(messages, object{"role": "system", "content": system})
	}
	pending, seen := map[string]bool{}, map[string]bool{}
	for _, v := range source {
		item := obj(v)
		role, content := str(item["role"]), item["content"]
		if !fields(item, "role", "content") || len(item) != 2 ||
			role != "user" && role != "assistant" && (!compat || role != "system") ||
			len(pending) != 0 && role != "user" {
			return nil, invalidRequest
		}
		if validText(content) {
			if len(pending) != 0 {
				return nil, invalidRequest
			}
			messages = append(messages, object{"role": role, "content": content})
			continue
		}
		blocks := arr(content)
		if len(blocks) == 0 {
			return nil, invalidRequest
		}
		var text strings.Builder
		textPresent := false
		calls, results := []any{}, []any{}
		for _, v := range blocks {
			block := obj(v)
			switch block["type"] {
			case "text":
				if !anthropicText(block, compat) || len(calls) != 0 || role == "user" && len(pending) != 0 {
					return nil, invalidRequest
				}
				textPresent = true
				text.WriteString(str(block["text"]))
			case "tool_use":
				cid, name := str(block["id"]), str(block["name"])
				if role != "assistant" || !fields(block, "type", "id", "name", "input") || cid == "" ||
					name == "" || seen[cid] || obj(block["input"]) == nil {
					return nil, invalidRequest
				}
				seen[cid], pending[cid] = true, true
				raw, err := json.Marshal(block["input"])
				if err != nil {
					return nil, err
				}
				calls = append(calls, toolCall(cid, name, string(raw)))
			case "tool_result":
				id, value := str(block["tool_use_id"]), block["content"]
				if role != "user" || !fields(block, "type", "tool_use_id", "content", "cache_control", "is_error") ||
					!pending[id] || !permittedCache(block, compat) {
					return nil, invalidRequest
				}
				if v, ok := block["is_error"]; ok {
					if _, valid := v.(bool); !compat || !valid {
						return nil, invalidRequest
					}
				}
				if parts := arr(value); compat && len(parts) == 1 && anthropicText(obj(parts[0]), true) {
					value = obj(parts[0])["text"]
				}
				if !validText(value) {
					return nil, invalidRequest
				}
				if block["is_error"] == true {
					value = "[Tool execution failed]\n" + str(value)
				}
				delete(pending, id)
				results = append(results, object{"role": "tool", "tool_call_id": id, "content": value})
			default:
				return nil, invalidRequest
			}
		}
		if role == "user" && len(pending) != 0 {
			return nil, invalidRequest
		}
		if len(results) != 0 {
			messages = append(messages, results...)
		}
		if len(results) == 0 || textPresent {
			message := object{"role": role, "content": text.String()}
			if len(calls) != 0 {
				message["tool_calls"] = calls
			}
			messages = append(messages, message)
		}
	}
	if len(pending) != 0 {
		return nil, invalidRequest
	}
	out := object{"model": payload["model"], "max_completion_tokens": limit, "stream": true, "messages": messages}
	if len(tools) != 0 {
		out["tools"] = tools
	}
	return out, nil
}

func emitAnthropic(w http.ResponseWriter, model, text string, calls []object) {
	emit := func(kind string, body object) error {
		body["type"] = kind
		return sse(w, kind, body)
	}
	message := object{"id": uid("msg_"), "type": "message", "role": "assistant", "model": model, "content": []any{},
		"stop_reason": nil, "stop_sequence": nil, "usage": object{"input_tokens": 0, "output_tokens": 0}}
	if emit("message_start", object{"message": message}) != nil {
		return
	}
	index := 0
	block := func(start, delta object) bool {
		if emit("content_block_start", object{"index": index, "content_block": start}) != nil ||
			emit("content_block_delta", object{"index": index, "delta": delta}) != nil ||
			emit("content_block_stop", object{"index": index}) != nil {
			return false
		}
		index++
		return true
	}
	if text != "" && !block(object{"type": "text", "text": ""}, object{"type": "text_delta", "text": text}) {
		return
	}
	stop := "end_turn"
	for _, call := range calls {
		stop = "tool_use"
		f := obj(call["function"])
		if !block(object{"type": "tool_use", "id": call["id"], "name": f["name"], "input": object{}},
			object{"type": "input_json_delta", "partial_json": f["arguments"]}) {
			return
		}
	}
	if emit("message_delta", object{"delta": object{"stop_reason": stop, "stop_sequence": nil}, "usage": object{"output_tokens": 0}}) == nil {
		_ = emit("message_stop", object{})
	}
}
