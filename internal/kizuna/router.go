package kizuna

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptrace"
	"os"
	"strings"
	"sync/atomic"
	"time"
)

type routeFailure struct {
	Connection string `json:"connection"`
	Model      string `json:"model"`
	Reason     string `json:"reason"`
}

type routeUnavailable struct {
	Role     string
	Attempts []routeFailure
}

func (e routeUnavailable) Error() string {
	reasons := make([]string, 0, len(e.Attempts))
	for _, attempt := range e.Attempts {
		reasons = append(reasons, fmt.Sprintf("%s/%s: %s", attempt.Connection, attempt.Model, attempt.Reason))
	}
	return fmt.Sprintf("no usable route for %s (%s)", e.Role, strings.Join(reasons, "; "))
}

// blockedRoute means the backend did not start inference on this request.
type blockedRoute struct{ reason string }

func (e blockedRoute) Error() string { return e.reason }

type coldRoute struct{}

func (coldRoute) Error() string { return "model is not resident" }

func (c *controller) residentManagement(route routeModel) string {
	for _, coordinator := range c.Routes["coordinator"] {
		if coordinator.source.kind == "local" && coordinator.model.Tag == route.model.Tag {
			return "protected_coordinator"
		}
	}
	if !route.adopt {
		return "unmanaged"
	}
	for _, candidates := range c.Routes {
		for _, other := range candidates {
			if !other.adopt && other.source.kind == "local" &&
				other.source.endpoint == route.source.endpoint && other.model.Tag == route.model.Tag {
				return "unmanaged"
			}
		}
	}
	return "adopted"
}

func (c *controller) routeStatus(ctx context.Context) object {
	status := object{}
	for _, role := range roles {
		candidates := make([]object, 0, len(c.Routes[role]))
		for _, route := range c.Routes[role] {
			record := object{"connection": route.connection, "model": route.model.Tag,
				"type": route.source.kind, "context": route.model.Context}
			if route.source.kind == "local" {
				if route.source.dedicated {
					record["dedicated"] = true
					record["min_memory_free_percent"] = route.source.minMemoryFree
				}
				record["adoption_authorized"] = route.adopt
				record["resident_verified"] = false
				instance, err := residentRoute(ctx, route)
				if err != nil {
					record["reason"] = err.Error()
					var cold coldRoute
					if errors.As(err, &cold) {
						record["cold_load"] = coldLoadCapability(route)
						if b, err := route.source.localBackend(); err == nil && b.kind == "lmstudio" {
							if inventory, err := b.lmInventory(ctx); err == nil && inventory[route.model.Tag] != nil {
								record["cold_model_fingerprint"] = coldModelFingerprint(inventory[route.model.Tag])
							}
						}
					}
				} else {
					record["resident_verified"] = true
					management := c.residentManagement(route)
					record["management"] = management
					if instance.Instance != "" {
						record["instance"] = instance.Instance
					}
					if management == "adopted" {
						if route.source.dedicated {
							record["unload"] = "under memory pressure when the dedicated runtime verifies idle"
						} else {
							record["unload"] = "requires dedicated LM Studio mode"
						}
					}
				}
			}
			candidates = append(candidates, record)
		}
		status[role] = candidates
	}
	return object{"routes": status}
}

func (c *controller) tryRoutes(ctx context.Context, role string, request chatRequest) (completion, routeModel, error) {
	exhausted := routeUnavailable{Role: role}
	for _, candidate := range c.Routes[role] {
		if err := ctx.Err(); err != nil {
			return completion{}, routeModel{}, err
		}
		result, err := c.inferRoute(ctx, candidate, request)
		if err == nil {
			return result, candidate, nil
		}
		var blocked blockedRoute
		if !errors.As(err, &blocked) {
			return completion{}, routeModel{}, err
		}
		exhausted.Attempts = append(exhausted.Attempts, routeFailure{candidate.connection, candidate.model.Tag, blocked.reason})
	}
	return completion{}, routeModel{}, exhausted
}

func (c *controller) inferRoute(ctx context.Context, route routeModel, request chatRequest) (completion, error) {
	if route.source.kind == "cloud" {
		return cloudInference(ctx, route, request)
	}
	var result completion
	release, err := c.lease(lanes)
	if err != nil {
		return result, err
	}
	defer release()
	if err := c.requireClear(lanes); err != nil {
		return result, err
	}
	before, residencyErr := residentRoute(ctx, route)
	b, err := route.source.localBackend()
	if err != nil {
		return result, err
	}
	if residencyErr != nil {
		var cold coldRoute
		if !errors.As(residencyErr, &cold) {
			return result, residencyErr
		}
		before, err = c.prepareColdRoute(ctx, route, b)
		if err != nil {
			return result, err
		}
	} else if route.source.dedicated {
		if err := c.ensureDedicatedMemory(ctx, route, before, b); err != nil {
			return result, err
		}
	}
	tag := route.model.Tag
	err = c.pending(route.model, "routed inference", func() error {
		if b.kind == "lmstudio" {
			result, err = b.completeLMStudio(ctx, before, route.model, request.messages, request.tools, request.limit, request.stream)
		} else {
			result, err = b.complete(ctx, route.model, request.messages, request.tools, request.limit, request.stream, false, false)
		}
		if err != nil {
			return err
		}
		var after resident
		if b.kind == "lmstudio" {
			after, err = b.lmResidentModel(ctx, tag)
		} else {
			var models map[string]resident
			models, err = b.loaded(ctx)
			after = models[tag]
		}
		if err != nil {
			return err
		}
		if after != before {
			return errors.New("resident model changed during inference")
		}
		return nil
	})
	return result, err
}

func residentRoute(ctx context.Context, route routeModel) (resident, error) {
	b, err := route.source.localBackend()
	if err != nil {
		return resident{}, err
	}
	if b.kind == "lmstudio" {
		loaded, err := b.lmResidentModel(ctx, route.model.Tag)
		if err != nil {
			return resident{}, blockedRoute{"requested LM Studio instance could not be verified: " + err.Error()}
		}
		if loaded.Identity == "" {
			return resident{}, coldRoute{}
		}
		if loaded.Context != route.model.Context {
			return resident{}, blockedRoute{"resident model context does not match the route"}
		}
		return loaded, nil
	}
	installed, err := b.tags(ctx)
	if err != nil {
		return resident{}, blockedRoute{"local provider inventory unavailable"}
	}
	tag := route.model.Tag
	if installed[tag] == "" {
		return resident{}, blockedRoute{"model is not installed"}
	}
	loaded, err := b.loaded(ctx)
	if err != nil {
		return resident{}, blockedRoute{"local model residency could not be verified"}
	}
	before, ok := loaded[tag]
	if !ok {
		// A model file size does not bound peak allocation at the requested context.
		return resident{}, coldRoute{}
	}
	if before.Identity != installed[tag] || before.Context != route.model.Context {
		return resident{}, blockedRoute{"resident model identity or context does not match the route"}
	}
	return before, nil
}

func cloudInference(ctx context.Context, route routeModel, request chatRequest) (completion, error) {
	var result completion
	apiKey := ""
	if route.source.keyEnv != "" {
		apiKey = os.Getenv(route.source.keyEnv)
		if apiKey == "" {
			return result, blockedRoute{"cloud credential is unavailable"}
		}
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute)
	defer cancel()
	path := "/chat/completions"
	tag := route.model.Tag
	payload := object{"model": tag}
	if route.source.provider == "anthropic" {
		path = "/messages"
		limit := request.limit
		if limit == 0 {
			limit = min(4096, max(1, route.model.Context/4))
		}
		payload["max_tokens"] = limit
		if err := manualAnthropicRequest(payload, request.messages, request.tools); err != nil {
			return result, blockedRoute{"request format is unsupported by the Anthropic route"}
		}
	} else {
		payload["messages"] = request.messages
		if request.limit > 0 {
			payload["max_completion_tokens"] = request.limit
		}
		if len(request.tools) > 0 {
			payload["tools"] = request.tools
		}
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return result, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, route.source.endpoint+path, bytes.NewReader(raw))
	if err != nil {
		return result, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	if route.source.provider == "anthropic" {
		req.Header.Set("Anthropic-Version", "2023-06-01")
		if apiKey != "" {
			req.Header.Set("X-API-Key", apiKey)
		}
	} else if apiKey != "" {
		req.Header.Set("Authorization", "Bearer "+apiKey)
	}
	var connected atomic.Bool
	ctx = httptrace.WithClientTrace(req.Context(), &httptrace.ClientTrace{
		GotConn: func(httptrace.GotConnInfo) { connected.Store(true) },
	})
	res, err := localHTTP.Do(req.WithContext(ctx))
	if err != nil {
		if !connected.Load() {
			return result, blockedRoute{"cloud provider could not be reached"}
		}
		return result, errors.New("cloud request outcome is uncertain")
	}
	defer res.Body.Close()
	switch res.StatusCode {
	case http.StatusUnauthorized, http.StatusForbidden, http.StatusNotFound, http.StatusTooManyRequests:
		return result, blockedRoute{fmt.Sprintf("cloud provider rejected request (HTTP %d)", res.StatusCode)}
	case http.StatusOK:
	default:
		return result, fmt.Errorf("cloud request outcome is uncertain (HTTP %d)", res.StatusCode)
	}
	raw, err = readLimited(res.Body, maxInput)
	if err != nil {
		return result, err
	}
	reply, err := decodeObject(raw)
	if err != nil {
		return result, err
	}
	var message object
	if route.source.provider == "anthropic" {
		message, err = manualAnthropicReply(reply, tag, request.tools)
	} else {
		message, err = normalizedReply(reply, tag, request.tools)
	}
	if err != nil {
		return result, err
	}
	result.calls, result.finish = arr(message["tool_calls"]), str(message["finish_reason"])
	result.reply = object{"model": tag, "message": message, "done_reason": result.finish}
	if request.stream {
		result.appendDeltas(str(message["content"]), result.calls, 0)
	}
	return result, nil
}
