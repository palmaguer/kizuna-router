package kizuna

import (
	"encoding/json"
	"maps"
	"net/http"
	"slices"
	"strings"
	"time"
	"unicode/utf8"
)

func validPatch(text string) bool {
	if !utf8.ValidString(text) || len(text) > 256*1024 {
		return false
	}
	for _, r := range text {
		if r < 32 && r != '\n' && r != '\t' || r == 127 {
			return false
		}
	}
	lines := strings.Split(strings.TrimSuffix(text, "\n"), "\n")
	end := len(lines) - 1
	if len(lines) < 3 || lines[0] != "*** Begin Patch" || lines[end] != "*** End Patch" {
		return false
	}
	pathOK := func(path string) bool {
		if path == "" || path != strings.TrimSpace(path) || strings.ContainsAny(path, "\\:\t") {
			return false
		}
		for _, part := range strings.Split(path, "/") {
			if part == "" || part == "." || part == ".." {
				return false
			}
		}
		return true
	}
	for i := 1; i < end; {
		line := lines[i]
		i++
		switch {
		case strings.HasPrefix(line, "*** Add File: "):
			if !pathOK(strings.TrimPrefix(line, "*** Add File: ")) || i >= end || !strings.HasPrefix(lines[i], "+") {
				return false
			}
			for i < end && strings.HasPrefix(lines[i], "+") {
				i++
			}
		case strings.HasPrefix(line, "*** Delete File: "):
			if !pathOK(strings.TrimPrefix(line, "*** Delete File: ")) {
				return false
			}
		case strings.HasPrefix(line, "*** Update File: "):
			if !pathOK(strings.TrimPrefix(line, "*** Update File: ")) {
				return false
			}
			if path, ok := strings.CutPrefix(lines[i], "*** Move to: "); i < end && ok {
				if !pathOK(path) {
					return false
				}
				i++
			}
			changed := false
			for i < end {
				hunk := lines[i]
				switch {
				case hunk == "@@", strings.HasPrefix(hunk, "@@ ") && len(hunk) > 3:
				case strings.HasPrefix(hunk, "+"), strings.HasPrefix(hunk, "-"):
					changed = true
				case strings.HasPrefix(hunk, " "):
				default:
					hunk = ""
				}
				if hunk == "" {
					break
				}
				i++
			}
			if !changed {
				return false
			}
			if i < end && lines[i] == "*** End of File" {
				i++
			}
		default:
			return false
		}
	}
	return true
}

func responseTools(source []any) ([]any, map[string][2]string, map[string]bool, error) {
	namespaces := map[string][2]string{}
	custom := map[string]bool{}
	flattened := []object{}
	for _, v := range source {
		t := obj(v)
		if t == nil {
			return nil, nil, nil, invalidRequest
		}
		if t["type"] != "namespace" {
			flattened = append(flattened, t)
			continue
		}
		name, children := str(t["name"]), arr(t["tools"])
		if !fields(t, "type", "name", "description", "tools") || name == "" || children == nil ||
			!validText(get(t, "description", "")) {
			return nil, nil, nil, invalidRequest
		}
		for _, v := range children {
			child := maps.Clone(obj(v))
			original := str(child["name"])
			if original == "" {
				return nil, nil, nil, invalidRequest
			}
			flat := name + "__" + original
			child["name"] = flat
			namespaces[flat] = [2]string{name, original}
			flattened = append(flattened, child)
		}
	}
	seen := map[string]bool{}
	var tools []any
	for _, t := range flattened {
		name := str(t["name"])
		if name == "" || seen[name] {
			return nil, nil, nil, invalidRequest
		}
		seen[name] = true
		var f object
		if t["type"] == "custom" {
			format := obj(t["format"])
			if !fields(t, "type", "name", "description", "format") || !fields(format, "type", "syntax", "definition") ||
				name != "apply_patch" || t["description"] != "The `apply_patch` tool can be used to edit files. This is a FREEFORM tool, so do not wrap the patch in JSON." ||
				format["type"] != "grammar" || format["syntax"] != "lark" ||
				digest([]byte(str(format["definition"]))) != "d6367f4826ed608c424b0a308f3d6163527df63c22513d089b91863552f8bfeb" {
				return nil, nil, nil, invalidRequest
			}
			custom[name] = true
			f = object{"name": name, "description": "Apply a patch. Put the complete freeform patch text in the input string.",
				"parameters": object{"type": "object", "properties": object{"input": object{"type": "string"}},
					"required": []any{"input"}, "additionalProperties": false}}
		} else {
			if !fields(t, "type", "name", "description", "parameters", "strict") ||
				t["type"] != "function" || obj(t["parameters"]) == nil || get(t, "strict", false) != false {
				return nil, nil, nil, invalidRequest
			}
			f = object{"name": name, "parameters": t["parameters"]}
			if v, ok := t["description"]; ok {
				if !validText(v) {
					return nil, nil, nil, invalidRequest
				}
				f["description"] = v
			}
		}
		tools = append(tools, object{"type": "function", "function": f})
	}
	return tools, namespaces, custom, nil
}

func translateResponses(payload object) (translation, error) {
	var t translation
	if !fields(payload, "model", "stream", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls", "store",
		"reasoning", "include", "prompt_cache_key", "client_metadata", "max_output_tokens") ||
		str(payload["model"]) == "" || payload["stream"] != true || len(arr(payload["input"])) == 0 ||
		get(payload, "store", false) != false || get(payload, "tool_choice", "auto") != "auto" {
		return t, invalidRequest
	}
	if v, ok := payload["parallel_tool_calls"]; ok {
		if _, ok := v.(bool); !ok {
			return t, invalidRequest
		}
	}
	if v, ok := payload["reasoning"]; ok {
		m := obj(v)
		if m == nil || len(m) != 0 && (len(m) != 1 || m["summary"] != "auto") {
			return t, invalidRequest
		}
	}
	if v, ok := payload["include"]; ok {
		a := arr(v)
		if len(a) != 1 || a[0] != "reasoning.encrypted_content" {
			return t, invalidRequest
		}
	}
	if v, ok := payload["prompt_cache_key"]; ok && str(v) == "" {
		return t, invalidRequest
	}
	if v, ok := payload["client_metadata"]; ok {
		meta := obj(v)
		if meta == nil {
			return t, invalidRequest
		}
		for _, value := range meta {
			if !validText(value) {
				return t, invalidRequest
			}
		}
	}
	source := arr(get(payload, "tools", []any{}))
	if source == nil {
		return t, invalidRequest
	}
	tools, namespaces, custom, err := responseTools(source)
	if err != nil {
		return t, err
	}
	messages := []any{}
	if v, ok := payload["instructions"]; ok {
		if str(v) == "" {
			return t, invalidRequest
		}
		messages = append(messages, object{"role": "system", "content": v})
	}
	pending, seen := map[string]bool{}, map[string]bool{}
	for _, v := range arr(payload["input"]) {
		item := obj(v)
		if item == nil || get(item, "status", "completed") != "completed" {
			return t, invalidRequest
		}
		kind := get(item, "type", "message")
		switch kind {
		case "message":
			role, content := str(item["role"]), item["content"]
			if !fields(item, "type", "id", "role", "content", "status") || len(pending) != 0 ||
				!slices.Contains([]string{"developer", "system", "user", "assistant"}, role) {
				return t, invalidRequest
			}
			if parts := arr(content); parts != nil {
				var value strings.Builder
				for _, v := range parts {
					p := obj(v)
					if !fields(p, "type", "text", "annotations") || p["type"] != "input_text" && p["type"] != "output_text" ||
						!validText(p["text"]) {
						return t, invalidRequest
					}
					if a, ok := p["annotations"]; ok && (arr(a) == nil || len(arr(a)) != 0) {
						return t, invalidRequest
					}
					value.WriteString(str(p["text"]))
				}
				content = value.String()
			}
			if !validText(content) {
				return t, invalidRequest
			}
			if role == "developer" {
				role = "system"
			}
			messages = append(messages, object{"role": role, "content": content})
		case "custom_tool_call", "function_call":
			isCustom := kind == "custom_tool_call"
			id, name := str(item["call_id"]), str(item["name"])
			if id == "" || name == "" || seen[id] {
				return t, invalidRequest
			}
			args := str(item["arguments"])
			if isCustom {
				data := str(item["input"])
				if !fields(item, "type", "id", "call_id", "name", "input", "status") || !custom[name] || !validPatch(data) {
					return t, invalidRequest
				}
				raw, err := json.Marshal(object{"input": data})
				if err != nil {
					return t, err
				}
				args = string(raw)
			} else {
				if !fields(item, "type", "id", "call_id", "name", "namespace", "arguments", "status") {
					return t, invalidRequest
				}
				if v, ok := item["namespace"]; ok {
					namespace := str(v)
					if namespace == "" {
						return t, invalidRequest
					}
					name = namespace + "__" + name
				} else if custom[name] {
					return t, invalidRequest
				}
				if _, err := decodeObject([]byte(args)); err != nil {
					return t, invalidRequest
				}
			}
			call := toolCall(id, name, args)
			if len(pending) != 0 {
				last := obj(messages[len(messages)-1])
				if last["role"] != "assistant" {
					return t, invalidRequest
				}
				last["tool_calls"] = append(arr(last["tool_calls"]), call)
			} else {
				messages = append(messages, object{"role": "assistant", "content": nil, "tool_calls": []any{call}})
			}
			seen[id], pending[id] = true, isCustom
		case "function_call_output", "custom_tool_call_output":
			id := str(item["call_id"])
			isCustom, ok := pending[id]
			if !ok || isCustom != (kind == "custom_tool_call_output") || !validText(item["output"]) ||
				!fields(item, "type", "id", "call_id", "output", "status") {
				return t, invalidRequest
			}
			delete(pending, id)
			messages = append(messages, object{"role": "tool", "tool_call_id": id, "content": item["output"]})
		default:
			return t, invalidRequest
		}
	}
	if len(pending) != 0 {
		return t, invalidRequest
	}
	out := object{"model": payload["model"], "stream": true, "messages": messages}
	if len(tools) != 0 {
		out["tools"] = tools
	}
	if v, ok := payload["max_output_tokens"]; ok {
		limit, ok := integer(v)
		if !ok || limit <= 0 {
			return t, invalidRequest
		}
		out["max_completion_tokens"] = limit
	}
	return translation{out, namespaces, custom}, nil
}

func emitResponses(w http.ResponseWriter, t translation, text string, calls []object) {
	const itemDone = "response.output_item.done"
	response := object{"id": uid("resp_"), "object": "response", "created_at": time.Now().Unix(),
		"status": "in_progress", "model": t.request["model"], "output": []any{}}
	if err := sse(w, "response.created", object{"type": "response.created", "response": response}); err != nil {
		return
	}
	output := []object{}
	emitItem := func(item object) error {
		index := len(output)
		output = append(output, item)
		return sse(w, itemDone, object{"type": itemDone, "output_index": index, "item": item})
	}
	if text != "" {
		item := object{"id": uid("msg_"), "type": "message", "status": "completed", "role": "assistant",
			"content": []any{object{"type": "output_text", "text": text, "annotations": []any{}}}}
		if err := emitItem(item); err != nil {
			return
		}
	}
	for _, call := range calls {
		f := obj(call["function"])
		name := str(f["name"])
		item := object{"id": uid("fc_"), "type": "function_call", "status": "completed", "call_id": call["id"], "name": name}
		if t.custom[name] {
			args, _ := decodeObject([]byte(str(f["arguments"])))
			item["id"], item["type"], item["input"] = uid("ctc_"), "custom_tool_call", args["input"]
		} else {
			item["arguments"] = f["arguments"]
		}
		if parts, ok := t.namespaces[name]; ok {
			item["namespace"], item["name"] = parts[0], parts[1]
		}
		if err := emitItem(item); err != nil {
			return
		}
	}
	response["output"], response["status"] = output, "completed"
	_ = sse(w, "response.completed", object{"type": "response.completed", "response": response})
}
