package kizuna

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

const tailSize = 16384

type outputTail struct {
	data      []byte
	truncated bool
}

func (t *outputTail) Write(p []byte) (int, error) {
	size := len(p)
	if size >= tailSize {
		t.truncated = t.truncated || size > tailSize || len(t.data) > 0
		t.data = append(t.data[:0], p[size-tailSize:]...)
		return size, nil
	}
	if extra := len(t.data) + size - tailSize; extra > 0 {
		t.truncated = true
		copy(t.data, t.data[extra:])
		t.data = t.data[:len(t.data)-extra]
	}
	t.data = append(t.data, p...)
	return size, nil
}

func argvList(value any) ([]string, error) {
	var args []string
	for _, a := range arr(value) {
		if s, ok := a.(string); ok && !strings.ContainsRune(s, 0) {
			args = append(args, s)
		} else {
			return nil, errors.New("invalid argv")
		}
	}
	if len(args) == 0 || args[0] == "" {
		return nil, errors.New("invalid argv")
	}
	return args, nil
}

func checkTimeout(value any, defaultSeconds float64) (time.Duration, error) {
	seconds := defaultSeconds
	if value != nil {
		n, ok := value.(json.Number)
		if !ok {
			return 0, errors.New("invalid timeout")
		}
		var err error
		seconds, err = n.Float64()
		if err != nil {
			return 0, err
		}
	}
	if !(seconds > 0 && seconds <= 3600) || math.IsNaN(seconds) {
		return 0, errors.New("invalid timeout")
	}
	return time.Duration(seconds * float64(time.Second)), nil
}

func runCheck(ctx context.Context, workspace, name string, argv []string, timeout time.Duration, env []string) (object, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Dir, cmd.Env = workspace, env
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
	cmd.WaitDelay = 250 * time.Millisecond
	var stdout, stderr outputTail
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	err := cmd.Wait()
	_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	timedOut := errors.Is(ctx.Err(), context.DeadlineExceeded)
	code := 0
	var exit *exec.ExitError
	switch {
	case timedOut:
		code = 124
	case errors.Is(ctx.Err(), context.Canceled):
		return nil, ctx.Err()
	case errors.As(err, &exit):
		code = exit.ExitCode()
		if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			code = -int(status.Signal())
		}
	case err != nil && !errors.Is(err, exec.ErrWaitDelay):
		return nil, err
	}
	return object{"check": name, "argv": argv, "workspace": workspace, "exit_code": code, "ok": code == 0,
		"timed_out": timedOut, "stdout": strings.ToValidUTF8(string(stdout.data), "\uFFFD"),
		"stderr":           strings.ToValidUTF8(string(stderr.data), "\uFFFD"),
		"stdout_truncated": stdout.truncated, "stderr_truncated": stderr.truncated}, nil
}

func (c cli) qa(args []string) (int, error) {
	f := c.flags("qa CHECK --workspace DIR --manifest FILE", "Run one operator-approved check from a trusted JSON manifest.")
	workspace := f.String("workspace", "", "Workspace directory")
	manifest := f.String("manifest", "", "Trusted JSON manifest")
	positionals, err := parseFlags(f, args, 1)
	if err != nil {
		return 0, err
	}
	if *workspace == "" || *manifest == "" {
		return 0, usageError("--workspace and --manifest are required")
	}
	dir, err := filepath.Abs(*workspace)
	if err != nil {
		return 0, err
	}
	dir, err = filepath.EvalSymlinks(dir)
	if err != nil {
		return 0, err
	}
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return 0, fmt.Errorf("not a workspace directory: %s", dir)
	}
	doc, err := readObject(*manifest)
	if err != nil {
		return 0, err
	}
	check := positionals[0]
	entry := obj(doc[check])
	if entry == nil {
		return 0, fmt.Errorf("%q is not a valid check in the trusted manifest", check)
	}
	argv, err := argvList(entry["argv"])
	if err != nil {
		return 0, err
	}
	timeout, err := checkTimeout(entry["timeout"], 300)
	if err != nil {
		return 0, err
	}
	result, err := runCheck(c.ctx, dir, check, argv, timeout, nil)
	if err != nil {
		return 0, err
	}
	code, _ := integer(result["exit_code"])
	return childExit(code), writeJSON(c.out, result)
}

func (c cli) guardedQA(args []string) (int, error) {
	const notice = "Approved tests execute as the operator and can modify files, access secrets, spawn processes, or cause external effects; this runner is not a sandbox."
	f := c.flags("guarded-qa CHECK --workspace DIR --manifest FILE --acknowledge-effects", notice)
	root := f.String("workspace", "", "Absolute workspace directory")
	manifest := f.String("manifest", "", "Trusted JSON manifest with a checks object")
	ack := f.Bool("acknowledge-effects", false, "Confirm approved tests can have external effects")
	values, err := parseFlags(f, args, 1)
	if err != nil {
		return 0, err
	}
	if !*ack || !filepath.IsAbs(*root) || *manifest == "" {
		return 0, usageError("--acknowledge-effects, an absolute --workspace and --manifest are required")
	}
	doc, err := readObject(*manifest)
	if err != nil {
		return 2, err
	}
	if len(doc) != 1 {
		return 2, errors.New("invalid manifest")
	}
	name := values[0]
	check, err := parseApprovedCheck(obj(obj(doc["checks"])[name]), false)
	if err != nil {
		return 2, err
	}
	fmt.Fprintln(c.err, notice)
	result, err := runCheck(c.ctx, *root, name, check.argv, check.timeout, nil)
	if err != nil {
		return 2, err
	}
	code := 0
	if result["ok"] != true {
		code = 1
	}
	delete(result, "ok")
	result["notice"] = notice
	return code, writeJSON(c.out, result)
}
