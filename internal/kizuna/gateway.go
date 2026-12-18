package kizuna

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"mime"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

const fallbackHeader = "X-Kizuna-Fallback-Model"

var gatewayBusy = errors.New("gateway busy or queue deadline exceeded")

type chatRequest struct {
	model        string
	messages     []any
	tools        []any
	stream       bool
	includeUsage bool
	limit        int
}

func validateChat(payload object) (chatRequest, error) {
	var request chatRequest
	bad := errors.New("invalid chat request")
	if !fields(payload, "model", "messages", "stream", "tools", "stream_options", "max_completion_tokens") {
		return request, bad
	}
	request.model = str(payload["model"])
	if request.model == "" || len(arr(payload["messages"])) == 0 {
		return request, bad
	}
	if v, present := payload["stream"]; present {
		var ok bool
		request.stream, ok = v.(bool)
		if !ok {
			return request, bad
		}
	}
	if v, present := payload["stream_options"]; present {
		opts := obj(v)
		if !request.stream || len(opts) != 1 || opts["include_usage"] != true {
			return request, bad
		}
		request.includeUsage = true
	}
	if v, present := payload["max_completion_tokens"]; present {
		n, ok := integer(v)
		if !ok || n <= 0 {
			return request, bad
		}
		request.limit = n
	}
	if v, present := payload["tools"]; present {
		input := arr(v)
		if input == nil {
			return request, bad
		}
		for _, item := range input {
			t := obj(item)
			f := obj(t["function"])
			if len(t) != 2 || t["type"] != "function" || !fields(f, "name", "description", "parameters", "strict") ||
				str(f["name"]) == "" || obj(f["parameters"]) == nil {
				return request, bad
			}
			if v, ok := f["strict"]; ok && v != false {
				return request, bad
			}
			if v, ok := f["description"]; ok && !validText(v) {
				return request, bad
			}
			f = maps.Clone(f)
			delete(f, "strict")
			request.tools = append(request.tools, object{"type": "function", "function": f})
		}
	}
	pending, seen := map[string]bool{}, map[string]bool{}
	for _, item := range arr(payload["messages"]) {
		m := obj(item)
		role, content := str(m["role"]), m["content"]
		if role == "user" && arr(content) != nil {
			parts := arr(content)
			if len(parts) == 0 {
				return request, bad
			}
			var joined strings.Builder
			for _, v := range parts {
				part := obj(v)
				if len(part) != 2 || part["type"] != "text" || !validText(part["text"]) {
					return request, bad
				}
				joined.WriteString(str(part["text"]))
			}
			content = joined.String()
		}
		if len(pending) != 0 && role != "tool" {
			return request, bad
		}
		switch role {
		case "user", "system", "assistant":
			if !fields(m, "role", "content", "tool_calls") || !validText(content) && (role != "assistant" || content != nil) {
				return request, bad
			}
			msg := object{"role": role, "content": str(content)}
			if v, present := m["tool_calls"]; present {
				calls := arr(v)
				if role != "assistant" || len(calls) == 0 {
					return request, bad
				}
				for _, v := range calls {
					call := obj(v)
					id := str(call["id"])
					if !validToolCall(v) || len(call) != 3 || len(obj(call["function"])) != 2 || seen[id] {
						return request, bad
					}
					pending[id], seen[id] = true, true
				}
				msg["tool_calls"] = calls
			}
			request.messages = append(request.messages, msg)
		case "tool":
			id := str(m["tool_call_id"])
			if len(m) != 3 || !validText(content) || !pending[id] {
				return request, bad
			}
			delete(pending, id)
			request.messages = append(request.messages, m)
		default:
			return request, bad
		}
	}
	if len(pending) != 0 {
		return request, bad
	}
	return request, nil
}

type gateway struct {
	controller *controller
	unload     bool
	wait       time.Duration
	maxWaiters int
	log        io.Writer
	confirm    confirmRoute
	token      string

	mu      sync.Mutex
	active  bool
	waiters []chan struct{}
}

func (g *gateway) release() {
	g.mu.Lock()
	defer g.mu.Unlock()
	if len(g.waiters) == 0 {
		g.active = false
		return
	}
	next := g.waiters[0]
	g.waiters = g.waiters[1:]
	close(next)
}

func (g *gateway) admit(ctx context.Context) error {
	g.mu.Lock()
	if !g.active {
		g.active = true
		g.mu.Unlock()
		return nil
	}
	if len(g.waiters) >= g.maxWaiters {
		g.mu.Unlock()
		return gatewayBusy
	}
	ticket := make(chan struct{})
	g.waiters = append(g.waiters, ticket)
	g.mu.Unlock()

	select {
	case <-ticket:
		return nil
	case <-ctx.Done():
		g.mu.Lock()
		for i, waiting := range g.waiters {
			if waiting == ticket {
				g.waiters = append(g.waiters[:i], g.waiters[i+1:]...)
				g.mu.Unlock()
				return gatewayBusy
			}
		}
		// A release handed us the slot at the deadline.
		g.mu.Unlock()
		g.release()
		return gatewayBusy
	}
}

func (g *gateway) infer(ctx context.Context, m model, work func(model) error) error {
	wait, cancel := context.WithTimeout(ctx, g.wait)
	defer cancel()
	if err := g.admit(wait); err != nil {
		return err
	}
	defer g.release()
	for wait.Err() == nil {
		err := g.controller.infer(ctx, m, g.unload, work)
		if !errors.Is(err, laneBusy) {
			return err
		}
		select {
		case <-wait.Done():
		case <-time.After(25 * time.Millisecond):
		}
	}
	return gatewayBusy
}

func jsonResponse(w http.ResponseWriter, code int, body object) {
	raw, err := json.Marshal(body)
	if err != nil {
		http.Error(w, "failed to encode response", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Content-Length", strconv.Itoa(len(raw)))
	w.Header().Set("Connection", "close")
	w.WriteHeader(code)
	_, _ = w.Write(raw)
}

func requestBody(r *http.Request) (object, error) {
	media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || media != "application/json" || len(r.TransferEncoding) != 0 ||
		r.ContentLength <= 0 || r.ContentLength > maxInput {
		return nil, errors.New("invalid request body")
	}
	raw, err := readLimited(r.Body, maxInput)
	if err != nil {
		return nil, err
	}
	return decodeObject(raw)
}

func usage(reply object) any {
	p, pok := integer(reply["prompt_eval_count"])
	c, cok := integer(reply["eval_count"])
	if !pok || !cok || p < 0 || c < 0 || p+c < 0 {
		return nil
	}
	return object{"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
}

func sse(w http.ResponseWriter, event string, body any) error {
	var data []byte
	switch body := body.(type) {
	case string:
		data = []byte(body)
	default:
		var err error
		data, err = json.Marshal(body)
		if err != nil {
			return err
		}
	}
	w.Header().Set("Content-Type", "text/event-stream")
	if event != "" {
		if _, err := fmt.Fprintf(w, "event: %s\n", event); err != nil {
			return err
		}
	}
	if _, err := fmt.Fprintf(w, "data: %s\n\n", data); err != nil {
		return err
	}
	return http.NewResponseController(w).Flush()
}

func validRouteToken(r *http.Request, token string) bool {
	return token == "" || subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), []byte("Bearer "+token)) == 1
}

func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if !validRouteToken(r, g.token) {
		jsonResponse(w, 401, object{"error": object{"message": "invalid gateway credential"}})
		return
	}
	if r.Method != "POST" || r.URL.RequestURI() != "/v1/chat/completions" {
		jsonResponse(w, 404, object{"error": object{"message": "not found"}})
		return
	}
	raw, err := requestBody(r)
	request, validation := validateChat(raw)
	requested := g.controller.byTag[request.model]
	if err != nil || validation != nil || requested.Tag == "" {
		jsonResponse(w, 400, object{"error": object{"message": "invalid request"}})
		return
	}
	var result completion
	if g.controller.Routes != nil {
		role := strings.TrimPrefix(requested.Tag, "role-")
		var selected routeModel
		wait, cancel := context.WithTimeout(r.Context(), g.wait)
		err = g.admit(wait)
		cancel()
		if err == nil {
			defer g.release()
			result, selected, err = g.controller.confirmedRoutes(r.Context(), role, request, g.confirm)
		}
		if err == nil && selected != g.controller.Routes[role][0] {
			w.Header().Set(fallbackHeader, url.QueryEscape(selected.connection+"/"+selected.model.Tag))
		}
	} else {
		err = g.infer(r.Context(), requested, func(selected model) error {
			if selected != requested {
				fmt.Fprintf(g.log, "kizuna-gateway: %q unavailable; using fallback %q\n", requested.Tag, selected.Tag)
				w.Header().Set(fallbackHeader, strings.ReplaceAll(url.QueryEscape(selected.Tag), "%3A", ":"))
			}
			var err error
			result, err = g.controller.api.complete(r.Context(), selected, request.messages, request.tools, request.limit, request.stream, false, false)
			return err
		})
	}
	if err != nil {
		w.Header().Del(fallbackHeader)
		var unavailable modelsUnavailable
		var exhausted routeUnavailable
		switch {
		case errors.As(err, &exhausted):
			jsonResponse(w, 424, object{"error": object{"code": "routes_unavailable", "message": exhausted.Error(),
				"role": exhausted.Role, "attempts": exhausted.Attempts}})
		case errors.As(err, &unavailable):
			fmt.Fprintf(g.log, "kizuna-gateway: %q and fallback %q unavailable; request stopped\n", unavailable.requested, unavailable.fallback)
			jsonResponse(w, 424, object{"error": object{"code": "models_unavailable", "message": unavailable.Error(),
				"requested_model": unavailable.requested, "fallback_model": unavailable.fallback}})
		case errors.Is(err, gatewayBusy):
			jsonResponse(w, 503, object{"error": object{"code": "gateway_busy", "message": gatewayBusy.Error()}})
		default:
			jsonResponse(w, 502, object{"error": object{"code": "inference_uncertain", "message": "inference failed or could not be verified; inspect controller status"}})
		}
		return
	}
	id, now := uid("chatcmpl-"), time.Now().Unix()
	if !request.stream {
		message := object{"role": "assistant", "content": obj(result.reply["message"])["content"]}
		if len(result.calls) != 0 {
			message["tool_calls"] = result.calls
		}
		jsonResponse(w, 200, object{"id": id, "object": "chat.completion", "created": now, "model": requested.Tag,
			"choices": []any{object{"index": 0, "message": message, "finish_reason": result.finish}}})
		return
	}
	w.Header().Set("Connection", "close")
	chunk := object{"id": id, "object": "chat.completion.chunk", "created": now, "model": requested.Tag}
	emit := func(delta object, finish any) error {
		chunk["choices"] = []any{object{"index": 0, "delta": delta, "finish_reason": finish}}
		return sse(w, "", chunk)
	}
	if len(result.deltas) == 0 {
		if err := emit(object{"role": "assistant"}, result.finish); err != nil {
			return
		}
	} else {
		result.deltas[0]["role"] = "assistant"
		for _, delta := range result.deltas {
			if err := emit(delta, nil); err != nil {
				return
			}
		}
		if err := emit(object{}, result.finish); err != nil {
			return
		}
	}
	if request.includeUsage {
		chunk["choices"], chunk["usage"] = []any{}, usage(result.reply)
		if err := sse(w, "", chunk); err != nil {
			return
		}
	}
	_ = sse(w, "", "[DONE]")
}

func startLocalServer(handler http.Handler, port int) (*http.Server, string, <-chan error, error) {
	listener, err := net.Listen("tcp4", net.JoinHostPort("127.0.0.1", strconv.Itoa(port)))
	if err != nil {
		return nil, "", nil, err
	}
	server := &http.Server{Handler: handler, ReadTimeout: 15 * time.Second, MaxHeaderBytes: 1 << 16}
	done := make(chan error, 1)
	go func() {
		err := server.Serve(listener)
		if errors.Is(err, http.ErrServerClosed) {
			err = nil
		}
		done <- err
	}()
	return server, "http://" + listener.Addr().String(), done, nil
}
