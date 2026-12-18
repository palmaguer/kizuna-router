package kizuna

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"
)

type coldLoadPlan struct {
	fingerprint string
	peakBytes   uint64
}

func parseColdLoadPlan(raw any, source connection, contextLength int) (coldLoadPlan, error) {
	m := obj(raw)
	fingerprint := str(m["model_fingerprint"])
	fingerprintBytes, fingerprintErr := hex.DecodeString(fingerprint)
	peak, ok := integer(m["peak_unified_bytes"])
	validatedContext, validContext := integer(m["context"])
	if source.provider != "lmstudio" || !source.dedicated {
		return coldLoadPlan{}, errors.New("a cold_load plan currently requires dedicated LM Studio")
	}
	if !fields(m, "model_fingerprint", "peak_unified_bytes", "context") || !ok || peak <= 0 ||
		!validContext || validatedContext != contextLength ||
		fingerprintErr != nil || len(fingerprintBytes) != sha256.Size || fingerprint != strings.ToLower(fingerprint) {
		return coldLoadPlan{}, errors.New("cold_load requires a lowercase model fingerprint, positive peak_unified_bytes and the unchanged validated context")
	}
	return coldLoadPlan{fingerprint: fingerprint, peakBytes: uint64(peak)}, nil
}

var lmMemoryEstimateLine = regexp.MustCompile(`(?m)^\s*Estimated Total Memory:[ \t]+([0-9]+(?:\.[0-9]+)?)[ \t]+(B|KB|MB|GB|KiB|MiB|GiB)[ \t]*\r?$`)

func (b backend) checkLMPeakEstimate(ctx context.Context, route routeModel) error {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	port := strings.TrimPrefix(b.origin, "http://127.0.0.1:")
	cmd := exec.CommandContext(ctx, "lms", "load", "--estimate-only", "--exact",
		"--context-length", strconv.Itoa(route.model.Context), "--host", "127.0.0.1", "--port", port, "--", route.model.Tag)
	cmd.Env = []string{"HOME=" + os.Getenv("HOME"), "PATH=" + os.Getenv("PATH"), "LM_API_TOKEN=" + b.token, "NO_COLOR=1"}
	raw, err := cmd.Output()
	if err != nil {
		return blockedRoute{"LM Studio did not return a read-only memory estimate for the specified model and context"}
	}
	reports := lmMemoryEstimateLine.FindAllStringSubmatch(string(raw), 2)
	if len(reports) != 1 {
		return blockedRoute{"LM Studio total RAM/VRAM estimate could not be parsed unambiguously"}
	}
	value, err := strconv.ParseFloat(reports[0][1], 64)
	scale := map[string]float64{"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30}[reports[0][2]]
	_, fraction, _ := strings.Cut(reports[0][1], ".")
	// Account for the runtime's rounded display before comparing with the
	// separately validated upper bound. The estimate alone never admits a load.
	estimate := math.Ceil((value + math.Pow10(-len(fraction))) * scale)
	if err != nil || value <= 0 || estimate > float64(route.cold.peakBytes) {
		return blockedRoute{"LM Studio's estimate exceeds the validated peak bound or could not be verified"}
	}
	return nil
}

func coldModelFingerprint(model object) string {
	// Include the selected artifact variant in addition to the model inventory identity.
	data, _ := json.Marshal([]any{lmIdentity(model), model["selected_variant"]})
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func coldLoadCapability(route routeModel) string {
	switch route.source.provider {
	case "lmstudio":
		if !route.source.dedicated {
			return "shared LM Studio cannot guarantee that a cold load preserves other instances"
		}
		if runtime.GOOS != "darwin" || runtime.GOARCH != "arm64" {
			return "cold loads require a verified unified memory topology; this platform is not supported"
		}
		if route.cold.peakBytes == 0 {
			return "no verified peak RAM/VRAM allocation bound is configured for this model and context"
		}
		return "configured unified-memory bound; must pass live admission checks"
	case "ollama":
		return "Ollama does not expose a verified peak allocation and a load that forbids eviction of protected models"
	case "omlx":
		return "oMLX does not expose a verified peak allocation and a load that forbids eviction of protected models"
	default:
		return "runtime cannot verify the peak allocation or protect existing instances"
	}
}

// darwinFreeBytes counts only currently free pages. Inactive pages, purgeable
// memory and swap are not credited to a cold load.
func darwinFreeBytes(ctx context.Context) (uint64, uint64, error) {
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	raw, err := exec.CommandContext(ctx, "/usr/bin/vm_stat").Output()
	if err != nil {
		return 0, 0, err
	}
	first, _, _ := strings.Cut(string(raw), "\n")
	_, page, found := strings.Cut(first, "page size of ")
	pageSize, err := strconv.ParseUint(strings.TrimSuffix(page, " bytes)"), 10, 64)
	if !found || err != nil || pageSize == 0 {
		return 0, 0, errors.New("cannot read memory page size")
	}
	var free uint64
	found = false
	for _, line := range strings.Split(string(raw), "\n") {
		if value, ok := strings.CutPrefix(line, "Pages free:"); ok {
			count, err := strconv.ParseUint(strings.TrimSuffix(strings.TrimSpace(value), "."), 10, 64)
			if err != nil || count > ^uint64(0)/pageSize {
				return 0, 0, errors.New("invalid free page count")
			}
			free, found = count*pageSize, true
			break
		}
	}
	totalRaw, err := exec.CommandContext(ctx, "/usr/sbin/sysctl", "-n", "hw.memsize").Output()
	if err != nil {
		return 0, 0, err
	}
	total, err := strconv.ParseUint(strings.TrimSpace(string(totalRaw)), 10, 64)
	if !found || err != nil || total == 0 || free > total {
		return 0, 0, errors.New("cannot verify available unified memory")
	}
	return free, total, nil
}

func (c *controller) prepareColdRoute(ctx context.Context, route routeModel, b backend) (resident, error) {
	if b.kind != "lmstudio" || !route.source.dedicated || route.cold.peakBytes == 0 ||
		runtime.GOOS != "darwin" || runtime.GOARCH != "arm64" {
		return resident{}, blockedRoute{"cold load blocked: " + coldLoadCapability(route)}
	}
	if err := b.requireLMAuthentication(ctx); err != nil {
		return resident{}, blockedRoute{"cold load requires authenticated dedicated LM Studio"}
	}
	checkArtifact := func() error {
		models, err := b.lmInventory(ctx)
		row := models[route.model.Tag]
		if err != nil || row["type"] != "llm" || coldModelFingerprint(row) != route.cold.fingerprint ||
			len(arr(row["loaded_instances"])) != 0 {
			return blockedRoute{"cold load model, selected variant, or empty residency could not be verified"}
		}
		if maxContext, ok := integer(row["max_context_length"]); !ok || route.model.Context > maxContext {
			return blockedRoute{"requested context could not be verified against the installed model's maximum"}
		}
		return nil
	}
	if err := checkArtifact(); err != nil {
		return resident{}, err
	}
	if err := b.checkLMPeakEstimate(ctx, route); err != nil {
		return resident{}, err
	}
	var available, required uint64
	fits := func() (bool, error) {
		free, total, err := c.coldMemory(ctx)
		if err != nil {
			return false, blockedRoute{"cannot verify the unified-memory budget for a cold load"}
		}
		reserve := total / 100 * uint64(route.source.minMemoryFree)
		if route.cold.peakBytes > total-reserve {
			return false, blockedRoute{"cold-load peak exceeds total memory minus the configured reserve"}
		}
		available, required = free, route.cold.peakBytes+reserve
		return available >= required, nil
	}
	ok, err := fits()
	if err != nil {
		return resident{}, err
	}
	if !ok {
		ok, err = c.reclaimDedicatedMemory(ctx, route, resident{}, b, fits)
		if err != nil {
			return resident{}, err
		}
	}
	if !ok {
		return resident{}, blockedRoute{fmt.Sprintf("cold load needs %d bytes including reserve; %d free after checking idle adopted models", required, available)}
	}
	if err := checkArtifact(); err != nil {
		return resident{}, err
	}
	ok, err = fits()
	if err != nil {
		return resident{}, err
	}
	if !ok {
		return resident{}, blockedRoute{"unified memory dropped below the cold-load budget before starting"}
	}
	var instance resident
	err = c.pending(route.model, "bounded cold load", func() error {
		reply, err := b.requestJSON(ctx, "/api/v1/models/load", object{"model": route.model.Tag, "context_length": route.model.Context})
		if err != nil {
			return fmt.Errorf("LM Studio cold load outcome could not be verified: %w", err)
		}
		instance, err = b.lmResidentModel(ctx, route.model.Tag)
		if err != nil || instance.Instance == "" || instance.Context != route.model.Context ||
			reply["status"] != "loaded" || reply["instance_id"] != instance.Instance {
			return errors.New("cold-loaded model instance or context could not be verified")
		}
		return nil
	})
	return instance, err
}
