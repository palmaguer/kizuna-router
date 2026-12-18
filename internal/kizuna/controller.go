package kizuna

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

var lanes = []string{"heavy", "light"}
var laneBusy = errors.New("lane busy")

type modelsUnavailable struct{ requested, fallback string }

func (e modelsUnavailable) Error() string { return "requested model and fallback are unavailable" }

type controller struct {
	settings
	api        backend
	state      string
	byTag      map[string]model
	light      model
	coldMemory func(context.Context) (free, total uint64, err error)
}

func newController(s settings) *controller {
	home, _ := os.UserHomeDir()
	c := &controller{
		settings: s, api: backendFor(s), state: filepath.Join(home, ".local", "state", "yama-agents"),
		byTag:      make(map[string]model, len(s.Models)),
		coldMemory: darwinFreeBytes,
	}
	for _, m := range s.Models {
		c.byTag[m.Tag] = m
		if m.Lane == "light" {
			c.light = m
		}
	}
	return c
}

func (c *controller) marker(lane string) string { return filepath.Join(c.state, lane+".pending") }

func (c *controller) lease(lanes []string) (func(), error) {
	if err := os.MkdirAll(c.state, 0700); err != nil {
		return nil, err
	}
	info, err := os.Lstat(c.state)
	if err != nil {
		return nil, err
	}
	if !info.IsDir() || info.Mode().Perm()&0077 != 0 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Getuid() {
		return nil, fmt.Errorf("state directory must be private and owned by you: %s", c.state)
	}
	var fds []int
	release := func() {
		for i := len(fds) - 1; i >= 0; i-- {
			syscall.Close(fds[i])
		}
	}
	for _, lane := range lanes {
		fd, err := syscall.Open(filepath.Join(c.state, lane+".lock"), syscall.O_CREAT|syscall.O_RDWR|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0600)
		if err != nil {
			release()
			return nil, err
		}
		fds = append(fds, fd)
		if err := syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
			release()
			if errors.Is(err, syscall.EWOULDBLOCK) {
				return nil, fmt.Errorf("%s lane busy; wait for the current command to finish: %w", lane, laneBusy)
			}
			return nil, err
		}
	}
	return release, nil
}

func (c *controller) requireClear(selected []string) error {
	for _, lane := range selected {
		if _, err := os.Lstat(c.marker(lane)); err == nil {
			return fmt.Errorf("%s lane has an incomplete operation; inspect status and use kizuna recover --confirm-idle only once the runtime is idle", lane)
		} else if !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	return nil
}

func (c *controller) pending(m model, action string, work func() error) error {
	path := c.marker(m.Lane)
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	err = writeJSON(f, object{"pid": os.Getpid(), "action": action, "tag": m.Tag, "at_unix": float64(time.Now().UnixNano()) / 1e9})
	if err == nil {
		err = f.Sync()
	}
	if err = errors.Join(err, f.Close()); err != nil {
		return err
	}
	if err := work(); err != nil {
		return err
	}
	return os.Remove(path)
}

func (c *controller) status(ctx context.Context) (object, error) {
	installed, err := c.api.tags(ctx)
	if err != nil {
		return nil, err
	}
	loaded, err := c.api.loaded(ctx)
	if err != nil {
		return nil, err
	}
	pending := object{}
	uncertain := []string{}
	for _, lane := range lanes {
		raw, err := readFile(c.marker(lane), maxInput)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, err
		}
		m, err := decode(raw)
		if err != nil {
			m = object{"details": "incomplete marker"}
		}
		pending[lane] = m
		uncertain = append(uncertain, lane)
	}
	profiles, resident := object{}, object{}
	for name, m := range c.Models {
		profiles[name] = object{"tag": m.Tag, "context": m.Context, "lane": m.Lane, "installed": installed[m.Tag] != ""}
	}
	for tag, value := range loaded {
		resident[tag] = object{c.api.identityKind(): value.Identity, "context": value.Context, "managed": c.byTag[tag].Tag != ""}
	}
	return object{"profiles": profiles, "roles": c.Roles, "resident": resident, "uncertain": uncertain, "pending": pending}, nil
}

func (c *controller) recover(ctx context.Context) (object, error) {
	release, err := c.lease(lanes)
	if err != nil {
		return nil, err
	}
	defer release()
	loaded, err := c.api.loaded(ctx)
	if err != nil {
		return nil, err
	}
	cleared := []string{}
	for _, lane := range lanes {
		if err := os.Remove(c.marker(lane)); err == nil {
			cleared = append(cleared, lane)
		} else if !errors.Is(err, os.ErrNotExist) {
			return nil, err
		}
	}
	return object{"cleared": cleared, "resident": keys(loaded)}, nil
}

func (c *controller) checked(ctx context.Context, installed map[string]string) (map[string]resident, error) {
	loaded, err := c.api.loaded(ctx)
	if err != nil {
		return nil, err
	}
	unknown := []string{}
	heavy := 0
	for _, tag := range keys(loaded) {
		m := c.byTag[tag]
		if m.Tag == "" {
			unknown = append(unknown, tag)
		}
		if m.Lane == "heavy" {
			heavy++
		}
	}
	if len(unknown) != 0 {
		return nil, fmt.Errorf("unmanaged resident model(s): %s; do not alter them with this tool", strings.Join(unknown, ", "))
	}
	if heavy > 1 {
		return nil, errors.New("more than one heavy model resident; resolve that outside this tool")
	}
	for tag, current := range loaded {
		if current.Identity != installed[tag] {
			return nil, fmt.Errorf("%s: resident %s does not match installed tag", tag, c.api.identityKind())
		}
	}
	return loaded, nil
}

func requireModel(m model, loaded map[string]resident) error {
	r, ok := loaded[m.Tag]
	if !ok {
		return fmt.Errorf("%s is not resident; run kizuna switch for its profile", m.Tag)
	}
	if r.Context != m.Context {
		return fmt.Errorf("%s: resident context %d, expected %d; allow it to expire or stop it manually once idle", m.Tag, r.Context, m.Context)
	}
	return nil
}

func (c *controller) change(ctx context.Context, m model, installed map[string]string, before map[string]resident, load bool) (map[string]resident, error) {
	action := "stop"
	expected := map[string]bool{}
	for tag := range before {
		expected[tag] = true
	}
	if load {
		action = "load"
		expected[m.Tag] = true
	} else {
		delete(expected, m.Tag)
	}
	var loaded map[string]resident
	err := c.pending(m, action, func() error {
		if err := c.api.setResident(ctx, m, load); err != nil {
			return err
		}
		wait, cancel := context.WithTimeout(ctx, 45*time.Second)
		defer cancel()
		for {
			var err error
			loaded, err = c.checked(wait, installed)
			if err != nil {
				return err
			}
			match := len(expected) == len(loaded)
			for tag := range loaded {
				match = match && expected[tag]
			}
			if match && (!load || requireModel(m, loaded) == nil) && (!expected[c.light.Tag] || requireModel(c.light, loaded) == nil) {
				return nil
			}
			select {
			case <-wait.Done():
				return fmt.Errorf("%s: expected residency or context could not be verified: %w", m.Tag, wait.Err())
			case <-time.After(250 * time.Millisecond):
			}
		}
	})
	return loaded, err
}

func (c *controller) switchModel(ctx context.Context, profile string, unload bool) (object, error) {
	release, err := c.lease(lanes)
	if err != nil {
		return nil, err
	}
	defer release()
	return c.switchLocked(ctx, profile, unload, false)
}

func (c *controller) switchLocked(ctx context.Context, profile string, unload, allowMissingLight bool) (object, error) {
	if err := c.requireClear(lanes); err != nil {
		return nil, err
	}
	target := c.Models[profile]
	if target.Tag == "" {
		return nil, fmt.Errorf("unknown profile: %s", profile)
	}
	installed, err := c.api.tags(ctx)
	if err != nil {
		return nil, err
	}
	lightAvailable := installed[c.light.Tag] != ""
	if !lightAvailable && !allowMissingLight {
		return nil, fmt.Errorf("%s is not installed; no models were changed", c.light.Tag)
	}
	if installed[target.Tag] == "" {
		return nil, fmt.Errorf("%s is not installed; no models were changed", target.Tag)
	}
	loaded, err := c.checked(ctx, installed)
	if err != nil {
		return nil, err
	}
	before := keys(loaded)
	var heavy string
	for tag := range loaded {
		if c.byTag[tag].Lane == "heavy" {
			heavy = tag
		}
	}
	mismatch := func(m model) bool {
		r, present := loaded[m.Tag]
		return present && r.Context != m.Context
	}
	lightMismatch, targetMismatch := mismatch(c.light), mismatch(target)
	if lightMismatch && target.Lane == "heavy" {
		return nil, fmt.Errorf("%s: resident context differs; prepare the coordinator profile separately before switching the heavy model", c.light.Tag)
	}
	if !unload && (lightMismatch || targetMismatch) {
		return nil, errors.New("resident context differs; use --allow-unload only after confirming that no external client is using it")
	}
	actions := []object{}
	change := func(m model, load bool) error {
		next, err := c.change(ctx, m, installed, loaded, load)
		if err != nil {
			return err
		}
		loaded = next
		action := "stop"
		if load {
			action = "load"
		}
		actions = append(actions, object{action: m.Tag})
		return nil
	}
	if lightMismatch {
		if err := change(c.light, false); err != nil {
			return nil, err
		}
	}
	if target.Lane == "heavy" && heavy != "" && (heavy != target.Tag || targetMismatch) {
		if !unload {
			return nil, fmt.Errorf("%s is resident; use --allow-unload after confirming that no external client is using it", heavy)
		}
		if err := change(c.byTag[heavy], false); err != nil {
			return nil, err
		}
	}
	if lightAvailable && loaded[c.light.Tag].Identity == "" {
		if err := change(c.light, true); err != nil {
			return nil, err
		}
	}
	if loaded[target.Tag].Identity == "" {
		if err := change(target, true); err != nil {
			return nil, err
		}
	}
	if lightAvailable {
		if err := requireModel(c.light, loaded); err != nil {
			return nil, err
		}
	}
	if err := requireModel(target, loaded); err != nil {
		return nil, err
	}
	var previous any
	if heavy != "" {
		previous = heavy
	}
	return object{"profile": profile, "model": target.Tag, "context": target.Context,
		c.api.identityKind(): installed[target.Tag], "previous_heavy": previous, "before": before,
		"resident": keys(loaded), "actions": actions}, nil
}

func (c *controller) run(ctx context.Context, role, prompt, task string, prepare, unload, noThink bool) (object, error) {
	profile := c.Roles[role]
	m := c.Models[profile]
	if m.Tag == "" {
		return nil, fmt.Errorf("unknown role: %s", role)
	}
	if noThink && c.Kind != "ollama" {
		return nil, errors.New("--no-think is unavailable for this runtime")
	}
	lock := []string{m.Lane}
	if prepare {
		lock = lanes
	}
	release, err := c.lease(lock)
	if err != nil {
		return nil, err
	}
	defer release()
	var transition any
	if prepare {
		transition, err = c.switchLocked(ctx, profile, unload, false)
		if err != nil {
			return nil, err
		}
	}
	if err := c.requireClear([]string{m.Lane}); err != nil {
		return nil, err
	}
	installed, err := c.api.tags(ctx)
	if err != nil {
		return nil, err
	}
	if installed[m.Tag] == "" {
		return nil, fmt.Errorf("%s is not installed", m.Tag)
	}
	verify := func() error {
		loaded, err := c.checked(ctx, installed)
		if err != nil {
			return err
		}
		return errors.Join(requireModel(m, loaded), requireModel(c.light, loaded))
	}
	if err := verify(); err != nil {
		return nil, err
	}
	var result completion
	err = c.pending(m, "chat", func() error {
		messages := []any{object{"role": "system", "content": prompt}, object{"role": "user", "content": task}}
		result, err = c.api.complete(ctx, m, messages, nil, 4096, false, true, noThink)
		if err != nil {
			return err
		}
		return verify()
	})
	if err != nil {
		return nil, err
	}
	reply := result.reply
	content := obj(reply["message"])["content"]
	if !nonblank(content) {
		return nil, fmt.Errorf("%s: no usable response content", m.Tag)
	}
	return object{"role": role, "profile": profile, "requested_model": m.Tag, "response_model": reply["model"],
		c.api.identityKind(): installed[m.Tag], "context": m.Context, "finish_reason": reply["done_reason"],
		"eval_count": reply["eval_count"], "total_duration_ns": reply["total_duration"], "transition": transition,
		"content": content}, nil
}

func (c *controller) infer(ctx context.Context, requested model, unload bool, work func(model) error) error {
	release, err := c.lease(lanes)
	if err != nil {
		return err
	}
	defer release()
	if err := c.requireClear(lanes); err != nil {
		return err
	}
	selected := requested
	if c.Fallback != "" {
		installed, err := c.api.tags(ctx)
		if err != nil {
			return err
		}
		if installed[requested.Tag] == "" {
			if installed[c.Fallback] == "" {
				return modelsUnavailable{requested.Tag, c.Fallback}
			}
			selected = c.byTag[c.Fallback]
		}
	}
	if unload {
		for profile, m := range c.Models {
			if m == selected {
				if _, err := c.switchLocked(ctx, profile, true, c.Fallback != ""); err != nil {
					return err
				}
				break
			}
		}
	}
	installed, err := c.api.tags(ctx)
	if err != nil {
		return err
	}
	if installed[selected.Tag] == "" {
		return fmt.Errorf("%s is not installed", selected.Tag)
	}
	required := []model{selected}
	if selected != c.light && (c.Fallback == "" || installed[c.light.Tag] != "") {
		required = append(required, c.light)
	}
	verify := func(inventory map[string]string) error {
		loaded, err := c.checked(ctx, inventory)
		if err != nil {
			return err
		}
		for _, m := range required {
			if installed[m.Tag] != inventory[m.Tag] {
				return errors.New("installed model identity changed during inference")
			}
			if err := requireModel(m, loaded); err != nil {
				return err
			}
		}
		return nil
	}
	if err := verify(installed); err != nil {
		return err
	}
	return c.pending(selected, "inference", func() error {
		if err := work(selected); err != nil {
			return err
		}
		current, err := c.api.tags(ctx)
		if err != nil {
			return err
		}
		return verify(current)
	})
}
