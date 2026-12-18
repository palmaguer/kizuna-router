package mcp

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
	"github.com/palmaguer/kizuna-router/internal/kizuna/approved"
)

func (p mcpPolicy) listChecks() object {
	checks := make([]object, 0, len(p.checks))
	names := make([]string, 0, len(p.checks))
	for name := range p.checks {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		check := p.checks[name]
		entry := object{"check": name, "argv": check.Args, "timeout_seconds": check.Timeout.Seconds()}
		if check.Description != "" {
			entry["description"] = check.Description
		}
		checks = append(checks, entry)
	}
	return object{"checks": checks}
}

func (p mcpPolicy) historyPath(runID string) (string, error) {
	id, prefixed := strings.CutPrefix(runID, "run_")
	if !prefixed || len(id) != 32 || strings.ToLower(id) != id {
		return "", errors.New("invalid run_id")
	}
	if _, err := hex.DecodeString(id); err != nil {
		return "", errors.New("invalid run_id")
	}
	stateHome := os.Getenv("XDG_STATE_HOME")
	if !filepath.IsAbs(stateHome) {
		home, err := os.UserHomeDir()
		if err != nil {
			return "", err
		}
		stateHome = filepath.Join(home, ".local", "state")
	}
	scope := commonfiles.Digest([]byte(p.workspace + "\x00" + p.path))
	return filepath.Join(stateHome, "kizuna", "qa-runs", scope, runID+".json"), nil
}

func (p mcpPolicy) runApprovedCheck(ctx context.Context, name string) object {
	check, ok := p.checks[name]
	if !ok {
		return mcpResult("check is not approved", true)
	}
	worktree := qaWorktree(ctx, p.workspace)
	started := time.Now().UTC()
	result := sandboxedCheck(ctx, p.workspace, name, check)
	result["started_at"] = started.Format(time.RFC3339Nano)
	result["finished_at"] = time.Now().UTC().Format(time.RFC3339Nano)
	result["worktree_before"] = worktree

	runID := jsondata.NewID("run_")
	path, err := p.historyPath(runID)
	if err == nil {
		result["run_id"] = runID
		err = commonfiles.CreateJSON(path, result)
	}
	if err != nil {
		delete(result, "run_id")
		result["history_error"] = fmt.Sprintf("could not save QA result: %v", err)
	}
	return mcpJSON(result, err != nil || result["ok"] != true)
}

func (p mcpPolicy) readQAResult(runID string) (object, error) {
	path, err := p.historyPath(runID)
	if err != nil {
		return nil, err
	}
	raw, err := commonfiles.ReadRegular(path, jsondata.MaxReply)
	if errors.Is(err, os.ErrNotExist) {
		return nil, errors.New("QA run not found for this workspace and policy")
	}
	if err != nil {
		return nil, err
	}
	result, err := jsondata.DecodeObject(raw)
	if err != nil || result["run_id"] != runID || result["workspace"] != p.workspace {
		return nil, errors.New("invalid stored QA result")
	}
	return result, nil
}

func qaWorktree(ctx context.Context, workspace string) object {
	// Git status can invoke repository-configured filters. Use the QA sandbox
	// for the snapshot as well as for the approved command.
	status := sandboxedCheck(ctx, workspace, "git status", approved.Check{
		Args: []string{"/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false",
			"status", "--porcelain=v2", "--branch", "--untracked-files=all", "--no-renames", "--", "."},
		Timeout: 5 * time.Second,
	})
	if status["ok"] != true {
		return object{"available": false, "error": status["stderr"]}
	}
	return object{"available": true, "git_status": status["stdout"], "truncated": status["stdout_truncated"]}
}
