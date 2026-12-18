package approved

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
)

type Check struct {
	Args        []string
	Timeout     time.Duration
	Description string
}

func ParseCheck(entry map[string]any, absolute bool) (Check, error) {
	allowed := []string{"argv", "timeout"}
	if absolute {
		allowed = append(allowed, "description")
	}
	if !jsondata.HasOnlyFields(entry, allowed...) || entry["timeout"] == nil {
		return Check{}, errors.New("expected argv and timeout")
	}
	if description, present := entry["description"]; present && !jsondata.IsString(description) {
		return Check{}, errors.New("check description must be a string")
	}
	argv, err := ParseArgv(entry["argv"])
	if err != nil {
		return Check{}, err
	}
	if absolute && !filepath.IsAbs(argv[0]) {
		return Check{}, errors.New("executable must be an absolute path")
	}
	timeout, err := ParseTimeout(entry["timeout"], 300)
	return Check{Args: argv, Timeout: timeout, Description: jsondata.AsString(entry["description"])}, err
}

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

func ParseArgv(value any) ([]string, error) {
	var args []string
	for _, a := range jsondata.AsArray(value) {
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

func ParseTimeout(value any, defaultSeconds float64) (time.Duration, error) {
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

func Run(ctx context.Context, workspace, name string, argv []string, timeout time.Duration, env []string) (map[string]any, error) {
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
	return map[string]any{"check": name, "argv": argv, "workspace": workspace, "exit_code": code, "ok": code == 0,
		"timed_out": timedOut, "stdout": strings.ToValidUTF8(string(stdout.data), "\uFFFD"),
		"stderr":           strings.ToValidUTF8(string(stderr.data), "\uFFFD"),
		"stdout_truncated": stdout.truncated, "stderr_truncated": stderr.truncated}, nil
}
