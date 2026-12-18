package kizuna

import (
	"bytes"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unicode"
)

var roles = []string{"coordinator", "architect", "developer", "qa", "docs"}

type model struct {
	Tag     string `json:"tag"`
	Context int    `json:"context"`
	Lane    string `json:"lane"`
}

type settings struct {
	Raw      object
	Endpoint string
	Kind     string
	Models   map[string]model
	Roles    map[string]string
	Fallback string
	Routes   map[string][]routeModel
}

func localOrigin(endpoint string) (string, error) {
	u, err := url.Parse(endpoint)
	if err != nil || endpoint != strings.TrimSpace(endpoint) {
		return "", errors.New("invalid runtime endpoint")
	}
	host := u.Hostname()
	if strings.EqualFold(host, "localhost") {
		host = "127.0.0.1"
	}
	ip := net.ParseIP(host)
	if u.Scheme != "http" || ip == nil || !ip.IsLoopback() || strings.Contains(host, ":") && ip.To4() != nil || u.User != nil ||
		(u.Path != "" && u.Path != "/") || u.RawPath != "" || u.RawQuery != "" || u.ForceQuery ||
		strings.Contains(endpoint, "#") || strings.HasSuffix(u.Host, ":") {
		return "", errors.New("runtime requires a loopback HTTP origin")
	}
	port := u.Port()
	if port != "" {
		p, err := strconv.ParseUint(port, 10, 16)
		if err != nil || p == 0 {
			return "", errors.New("invalid runtime port")
		}
		host = net.JoinHostPort(host, strconv.FormatUint(p, 10))
	} else if strings.Contains(host, ":") {
		host = "[" + host + "]"
	}
	return "http://" + host, nil
}

func validTag(tag string) bool {
	if tag == "" {
		return false
	}
	lower := strings.ToLower(tag)
	name, _, _ := strings.Cut(lower, ":")
	if strings.HasSuffix(name, "-cloud") || strings.HasSuffix(lower, "-cloud") || strings.HasSuffix(lower, ":cloud") {
		return false
	}
	for _, r := range tag {
		if unicode.IsSpace(r) || !unicode.IsPrint(r) {
			return false
		}
	}
	return true
}

func parseSettings(data object) (settings, error) {
	if _, registered := data["routes"]; registered {
		return readRoutes(data)
	}
	s := settings{Raw: data, Models: map[string]model{}, Roles: map[string]string{}}
	providers, assignments := obj(data["providers"]), obj(data["roles"])
	if !fields(data, "providers", "roles", "connection") || len(providers) == 0 || len(assignments) != len(roles) {
		return s, errors.New("configuration must contain providers and exactly the five roles")
	}
	tags := map[string]bool{}
	light := 0
	for name, value := range providers {
		entry := obj(value)
		if name == "" || name != strings.TrimSpace(name) || !fields(entry, "type", "endpoint", "model", "weight", "context", "verified", "listed", "remote_opt_in") {
			return s, errors.New("invalid profile or provider field")
		}
		kind := str(entry["type"])
		if kind != "ollama" && kind != "lmstudio" {
			return s, errors.New("only Ollama and LM Studio are supported as managed runtimes")
		}
		for _, key := range []string{"verified", "listed", "remote_opt_in"} {
			if v, present := entry[key]; present {
				if _, ok := v.(bool); !ok {
					return s, errors.New("invalid provider flag")
				}
			}
		}
		endpoint, err := localOrigin(str(entry["endpoint"]))
		if err != nil {
			return s, err
		}
		tag, lane := str(entry["model"]), str(entry["weight"])
		context, ok := integer(entry["context"])
		if !validTag(tag) || (lane != "light" && lane != "heavy") || !ok || context <= 0 {
			return s, errors.New("invalid model, lane or explicit context")
		}
		if tags[tag] || s.Kind != "" && (kind != s.Kind || endpoint != s.Endpoint) {
			return s, errors.New("models must have unique tags and share one backend and endpoint")
		}
		tags[tag] = true
		s.Kind, s.Endpoint = kind, endpoint
		s.Models[name] = model{tag, context, lane}
		if lane == "light" {
			light++
		}
	}
	if light != 1 {
		return s, errors.New("exactly one light model is required")
	}
	for _, role := range roles {
		profile := str(assignments[role])
		if _, ok := s.Models[profile]; !ok {
			return s, errors.New("role references an unknown profile")
		}
		s.Roles[role] = profile
	}
	if s.Models[s.Roles["coordinator"]].Lane != "light" {
		return s, errors.New("coordinator must use the light model")
	}
	if v, exists := data["connection"]; exists {
		connection := obj(v)
		fallback := s.Models[str(connection["fallback"])]
		if len(connection) != 2 || !nonblank(connection["name"]) || fallback.Tag == "" {
			return s, errors.New("invalid connection name or fallback profile")
		}
		s.Fallback = fallback.Tag
	}
	return s, nil
}

func configPath() string {
	base := os.Getenv("XDG_CONFIG_HOME")
	if !filepath.IsAbs(base) {
		home, _ := os.UserHomeDir()
		base = filepath.Join(home, ".config")
	}
	return filepath.Join(base, "kizuna", "runtime.json")
}

func loadSettings(path string) (settings, error) {
	if path == "" {
		path = configPath()
	}
	raw, err := readObject(path)
	if errors.Is(err, os.ErrNotExist) {
		return settings{}, fmt.Errorf("%s was not found. Assign registered roles with kizuna config set-role --registered, or run kizuna connect --legacy --interactive", path)
	}
	if err != nil {
		return settings{}, err
	}
	s, err := parseSettings(raw)
	if err == nil && s.Routes != nil && len(s.Roles) != len(roles) {
		return s, errors.New("assign all five roles with kizuna config set-role --registered before starting a runtime")
	}
	return s, err
}

func writeConfig(path string, data object, previous *configSnapshot) error {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".kizuna-config-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if previous != nil {
		err = tmp.Chown(-1, int(previous.stat.Gid))
		if err == nil {
			err = tmp.Chmod(previous.mode)
		}
	}
	if err == nil {
		err = writeJSON(tmp, data)
	}
	if err == nil {
		err = tmp.Sync()
	}
	closeErr := tmp.Close()
	if err != nil || closeErr != nil {
		return errors.Join(err, closeErr)
	}
	if previous == nil {
		return os.Link(tmp.Name(), path)
	}
	current, err := snapshotConfig(path)
	if err != nil {
		return err
	}
	if !sameSnapshot(current.stat, previous.stat) || !bytes.Equal(current.raw, previous.raw) {
		return errors.New("configuration changed since it was read")
	}
	return os.Rename(tmp.Name(), path)
}

type configSnapshot struct {
	raw  []byte
	stat *syscall.Stat_t
	mode os.FileMode
}

func sameSnapshot(a, b *syscall.Stat_t) bool {
	return a.Dev == b.Dev && a.Ino == b.Ino && a.Uid == b.Uid && a.Gid == b.Gid &&
		a.Nlink == b.Nlink && a.Mode == b.Mode && a.Size == b.Size && sameStatTimes(a, b)
}

func snapshotConfig(path string) (*configSnapshot, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	stat := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || stat.Nlink != 1 || int(stat.Uid) != os.Geteuid() {
		return nil, errors.New("configuration must be an owned regular file with one link")
	}
	raw, err := readLimited(f, maxInput)
	if err != nil {
		return nil, err
	}
	after, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if !sameSnapshot(stat, after.Sys().(*syscall.Stat_t)) {
		return nil, errors.New("configuration changed while reading")
	}
	return &configSnapshot{raw, stat, info.Mode().Perm()}, nil
}
