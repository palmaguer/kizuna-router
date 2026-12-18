package kizuna

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"time"
)

type runtimeMemoryFloor int

func (floor *runtimeMemoryFloor) addFlag(f *flag.FlagSet) {
	f.Func("min-memory-free-percent", "Override the dedicated LM Studio memory floor for this execution (1–99)", func(value string) error {
		n, err := strconv.Atoi(value)
		if err != nil || n < 1 || n > 99 {
			return errors.New("memory floor must be an integer from 1 to 99")
		}
		*floor = runtimeMemoryFloor(n)
		return nil
	})
}

func (floor runtimeMemoryFloor) apply(s settings) error {
	if floor == 0 {
		return nil
	}
	dedicated := false
	for _, candidates := range s.Routes {
		for i := range candidates {
			if candidates[i].source.dedicated {
				candidates[i].source.minMemoryFree = int(floor)
				dedicated = true
			}
		}
	}
	if !dedicated {
		return usageError("--min-memory-free-percent requires a dedicated LM Studio connection in the configured routes")
	}
	return nil
}

func (c connection) localBackend() (backend, error) {
	b := backend{origin: c.endpoint, kind: c.provider}
	if c.keyEnv != "" {
		b.token = os.Getenv(c.keyEnv)
		if b.token == "" {
			return b, blockedRoute{"LM Studio API token environment variable is unset"}
		}
	}
	return b, nil
}

func (b backend) requireLMAuthentication(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, b.origin+"/api/v1/models", nil)
	if err != nil {
		return err
	}
	res, err := localHTTP.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusUnauthorized && res.StatusCode != http.StatusForbidden {
		return errors.New("dedicated LM Studio must reject unauthenticated access")
	}
	return nil
}

func freeMemoryPercent(ctx context.Context) (int, error) {
	switch runtime.GOOS {
	case "darwin":
		ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
		defer cancel()
		out, err := exec.CommandContext(ctx, "/usr/bin/memory_pressure", "-Q").Output()
		if err != nil {
			return 0, err
		}
		for _, line := range strings.Split(string(out), "\n") {
			if value, ok := strings.CutPrefix(line, "System-wide memory free percentage: "); ok {
				n, err := strconv.Atoi(strings.TrimSuffix(strings.TrimSpace(value), "%"))
				if err == nil && n >= 0 && n <= 100 {
					return n, nil
				}
			}
		}
	case "linux":
		data, err := os.ReadFile("/proc/meminfo")
		if err != nil {
			return 0, err
		}
		var total, available int64
		haveAvailable := false
		for _, line := range strings.Split(string(data), "\n") {
			fields := strings.Fields(line)
			if len(fields) != 3 || fields[2] != "kB" {
				continue
			}
			switch fields[0] {
			case "MemTotal:":
				total, _ = strconv.ParseInt(fields[1], 10, 64)
			case "MemAvailable:":
				available, err = strconv.ParseInt(fields[1], 10, 64)
				haveAvailable = err == nil
			}
		}
		if haveAvailable && total > 0 && available >= 0 && available <= total {
			return int(100 * (float64(available) / float64(total))), nil
		}
	}
	return 0, errors.New("host memory headroom is unavailable")
}

type lmInstanceKey struct {
	model, instance string
}

func (b backend) idleLMInstances(ctx context.Context) (map[lmInstanceKey]bool, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	// An explicit host pins the probe to the same API server as the unload.
	port := strings.TrimPrefix(b.origin, "http://127.0.0.1:")
	cmd := exec.CommandContext(ctx, "lms", "ps", "--json", "--host", "127.0.0.1", "--port", port)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=" + os.Getenv("PATH"), "LM_API_TOKEN=" + b.token}
	raw, err := cmd.Output()
	if err != nil {
		return nil, errors.New("lms ps could not verify activity on the dedicated endpoint")
	}
	doc, err := decode(raw)
	rows := arr(doc)
	if err != nil || rows == nil {
		return nil, errors.New("lms ps returned an invalid activity response")
	}
	result := map[lmInstanceKey]bool{}
	seen := map[lmInstanceKey]bool{}
	for _, value := range rows {
		entry := obj(value)
		key := lmInstanceKey{str(entry["modelKey"]), str(entry["identifier"])}
		if key.model == "" || key.instance == "" {
			continue
		}
		queued, ok := integer(entry["queued"])
		result[key] = !seen[key] && str(entry["status"]) == "idle" && ok && queued == 0
		seen[key] = true
	}
	return result, nil
}

// ensureDedicatedMemory runs under both runtime leases and with no unresolved
// operation. The operator provisions the headless instance and assigns its
// credential exclusively to Kizuna, so clients cannot enqueue work directly.
func (c *controller) ensureDedicatedMemory(ctx context.Context, target routeModel, before resident, b backend) error {
	if err := b.requireLMAuthentication(ctx); err != nil {
		return blockedRoute{"could not verify dedicated LM Studio authentication: " + err.Error()}
	}
	floor := target.source.minMemoryFree
	available, err := freeMemoryPercent(ctx)
	if err != nil {
		return blockedRoute{"could not verify memory headroom on the dedicated host"}
	}
	fits := func() (bool, error) {
		n, err := freeMemoryPercent(ctx)
		if err != nil {
			return false, blockedRoute{"could not recheck host memory headroom"}
		}
		available = n
		return available >= floor, nil
	}
	if available < floor {
		if _, err := c.reclaimDedicatedMemory(ctx, target, before, b, fits); err != nil {
			return err
		}
	}
	if available >= floor {
		return nil
	}
	return blockedRoute{fmt.Sprintf("host memory headroom is %d%%; required %d%% after checking idle adopted models", available, floor)}
}

// reclaimDedicatedMemory attempts a verified idle eviction only while the
// caller's admission check still says that more memory is needed.
func (c *controller) reclaimDedicatedMemory(ctx context.Context, target routeModel, before resident, b backend, fits func() (bool, error)) (bool, error) {
	for _, role := range roles {
		candidates := c.Routes[role]
		for i := len(candidates) - 1; i >= 0; i-- {
			candidate := candidates[i]
			if candidate.source != target.source || candidate.model.Tag == target.model.Tag ||
				c.residentManagement(candidate) != "adopted" {
				continue
			}
			instance, err := residentRoute(ctx, candidate)
			if err != nil || instance.Instance == before.Instance {
				continue
			}
			idle, err := b.idleLMInstances(ctx)
			if err != nil {
				return false, blockedRoute{err.Error()}
			}
			if !idle[lmInstanceKey{candidate.model.Tag, instance.Instance}] {
				continue
			}
			current, err := b.lmResidentModel(ctx, candidate.model.Tag)
			if err != nil || current != instance {
				continue
			}
			ok, err := fits()
			if err != nil || ok {
				return ok, err
			}
			err = c.pending(candidate.model, "unload idle adopted instance", func() error {
				reply, err := b.requestJSON(ctx, "/api/v1/models/unload", object{"instance_id": instance.Instance})
				if err != nil || reply["instance_id"] != instance.Instance {
					return errors.New("LM Studio unload outcome could not be verified")
				}
				remaining, err := b.lmResidentModel(ctx, candidate.model.Tag)
				if err != nil || remaining.Identity != "" {
					return errors.New("adopted instance removal could not be verified")
				}
				return nil
			})
			if err != nil {
				return false, err
			}
			currentTarget, err := b.lmResidentModel(ctx, target.model.Tag)
			if err != nil || currentTarget != before {
				return false, errors.New("requested instance changed while freeing memory")
			}
			ok, err = fits()
			if err != nil || ok {
				return ok, err
			}
		}
	}
	return false, nil
}
