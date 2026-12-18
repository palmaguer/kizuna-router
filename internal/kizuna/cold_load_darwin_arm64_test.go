package kizuna

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func TestDedicatedColdLoadChecksBudgetBeforeLoading(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	lmsDir := t.TempDir()
	t.Setenv("PATH", lmsDir+":"+os.Getenv("PATH"))
	if err := os.WriteFile(filepath.Join(lmsDir, "lms"), []byte("#!/bin/sh\nprintf 'Estimated Total Memory: 12 MB\\n'\n"), 0700); err != nil {
		t.Fatal(err)
	}
	const MiB = 1 << 20
	for _, scenario := range []struct {
		name     string
		free     uint64
		wantLoad bool
	}{{"insufficient", 32 * MiB, false}, {"admitted", 256 * MiB, true}} {
		t.Run(scenario.name, func(t *testing.T) {
			row := object{"key": "test", "type": "llm", "format": "mlx",
				"max_context_length": 8192, "loaded_instances": []any{}}
			loaded := false
			mutations := []string{}
			var mu sync.Mutex
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				mu.Lock()
				defer mu.Unlock()
				if r.Header.Get("Authorization") != "Bearer test-token" {
					w.WriteHeader(http.StatusUnauthorized)
					return
				}
				switch r.URL.Path {
				case "/api/v1/models":
					instances := []any{}
					if loaded {
						instances = append(instances, object{"id": "verified-instance", "config": object{"context_length": 4096}})
					}
					row["loaded_instances"] = instances
					_ = json.NewEncoder(w).Encode(object{"models": []any{row}})
				case "/api/v1/models/load":
					mutations = append(mutations, r.URL.Path)
					var input map[string]any
					if err := json.NewDecoder(r.Body).Decode(&input); err != nil || input["model"] != "test" || input["context_length"] != float64(4096) {
						t.Errorf("unexpected load request: %v (%v)", input, err)
					}
					loaded = true
					_ = json.NewEncoder(w).Encode(object{"status": "loaded", "instance_id": "verified-instance"})
				default:
					mutations = append(mutations, r.URL.Path)
					w.WriteHeader(http.StatusBadRequest)
				}
			}))
			defer server.Close()
			candidate := routeModel{
				connection: "dedicated",
				source:     connection{kind: "local", provider: "lmstudio", endpoint: server.URL, dedicated: true, minMemoryFree: 10},
				model:      model{"test", 4096, "heavy"}, adopt: true,
				cold: coldLoadPlan{fingerprint: coldModelFingerprint(row), peakBytes: 64 * MiB},
			}
			c := newController(settings{})
			c.coldMemory = func(context.Context) (uint64, uint64, error) { return scenario.free, 1024 * MiB, nil }
			release, err := c.lease(lanes)
			if err != nil {
				t.Fatal(err)
			}
			defer release()
			result, err := c.prepareColdRoute(context.Background(), candidate, backend{origin: server.URL, kind: "lmstudio", token: "test-token"})
			mu.Lock()
			defer mu.Unlock()
			if scenario.wantLoad {
				if err != nil || result.Instance != "verified-instance" || len(mutations) != 1 {
					t.Fatalf("expected a verified load, got %v, %v, %v", result, err, mutations)
				}
			} else {
				var blocked blockedRoute
				if !errors.As(err, &blocked) || !strings.Contains(err.Error(), "cold load needs") || len(mutations) != 0 {
					t.Fatalf("expected no mutation, got %v, %v", err, mutations)
				}
			}
		})
	}
}
