package kizuna

import (
	"bufio"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

type connection struct {
	kind          string
	provider      string
	endpoint      string
	keyEnv        string
	dedicated     bool
	minMemoryFree int
}

var connectionName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]*$`)
var environmentName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

func connectionsPath() string {
	return filepath.Join(filepath.Dir(configPath()), "connections.json")
}

func parseConnection(entry object) (connection, error) {
	c := connection{kind: str(entry["type"]), provider: str(entry["provider"]), endpoint: str(entry["endpoint"]), keyEnv: str(entry["api_key_env"])}
	if raw, exists := entry["dedicated"]; exists {
		var ok bool
		c.dedicated, ok = raw.(bool)
		if !ok {
			return connection{}, errors.New("dedicated must be a boolean")
		}
	}
	if raw, exists := entry["min_memory_free_percent"]; exists {
		var ok bool
		c.minMemoryFree, ok = integer(raw)
		if !ok || !c.dedicated || c.minMemoryFree < 1 || c.minMemoryFree > 99 {
			return connection{}, errors.New("minimum memory free percentage requires a dedicated connection and a value from 1 to 99")
		}
	}
	if c.dedicated {
		if c.kind != "local" || c.provider != "lmstudio" || c.keyEnv == "" {
			return connection{}, errors.New("dedicated mode requires local LM Studio and an exclusive API token environment variable")
		}
		if c.minMemoryFree == 0 {
			c.minMemoryFree = 10
		}
	}
	if key, set := entry["api_key_env"]; set && !environmentName.MatchString(str(key)) {
		return connection{}, errors.New("API key must reference an environment variable")
	}
	if !fields(entry, "type", "provider", "endpoint", "api_key_env", "dedicated", "min_memory_free_percent") ||
		c.endpoint != strings.TrimSpace(c.endpoint) {
		return connection{}, errors.New("invalid connection fields")
	}
	switch c.kind {
	case "local":
		if c.provider != "ollama" && c.provider != "lmstudio" {
			return connection{}, errors.New("local registration supports ollama and lmstudio")
		}
		if c.keyEnv != "" && c.provider != "lmstudio" {
			return connection{}, errors.New("local API token references are supported only with LM Studio")
		}
		origin, err := localOrigin(c.endpoint)
		if err != nil {
			return connection{}, err
		}
		c.endpoint = origin
		if c.dedicated && !strings.HasPrefix(origin, "http://127.0.0.1:") {
			return connection{}, errors.New("dedicated LM Studio requires a 127.0.0.1 endpoint with an explicit port")
		}
	case "cloud":
		if c.provider != "openai" && c.provider != "anthropic" {
			return connection{}, errors.New("cloud protocol must be openai or anthropic")
		}
		u, err := discoveryEndpoint(c.endpoint, true)
		if err != nil || u.Scheme != "https" || net.ParseIP(u.Hostname()).IsLoopback() {
			return connection{}, errors.New("cloud connection requires a non-loopback HTTPS base URL")
		}
		c.endpoint = strings.TrimRight(u.String(), "/")
	default:
		return connection{}, errors.New("connection type must be local or cloud")
	}
	return c, nil
}

func connectionRegistry(path string) (object, *configSnapshot, error) {
	snapshot, err := snapshotConfig(path)
	if errors.Is(err, os.ErrNotExist) {
		return object{}, nil, nil
	}
	if err != nil {
		return nil, nil, err
	}
	doc, err := decodeObject(snapshot.raw)
	if err != nil {
		return nil, nil, err
	}
	entries := obj(doc["connections"])
	if len(doc) != 1 || entries == nil {
		return nil, nil, errors.New("expected a connection registry containing a connections object")
	}
	for name, entry := range entries {
		if !connectionName.MatchString(name) {
			return nil, nil, fmt.Errorf("invalid connection name: %q", name)
		}
		if _, err := parseConnection(obj(entry)); err != nil {
			return nil, nil, fmt.Errorf("connection %q: %w", name, err)
		}
	}
	return entries, snapshot, nil
}

func (c cli) registerConnection(args []string) error {
	f := c.flags("connect [options]", "Register a named local or cloud connection separately from role assignments. For single-provider runtime setup, use kizuna connect --legacy --help.")
	path := f.String("config", "", "Absolute path to connections.json (default: next to runtime.json)")
	name := f.String("name", "", "Connection name")
	kind := f.String("type", "", "local or cloud")
	provider := f.String("provider", "", "Local runtime (ollama, lmstudio) or cloud protocol (openai, anthropic)")
	endpoint := f.String("endpoint", "", "Local HTTP origin or cloud HTTPS base URL")
	keyEnv := f.String("api-key-env", "", "Environment variable containing the cloud API key or LM Studio token")
	dedicated := f.Bool("dedicated", false, "Declare an authenticated LM Studio instance used exclusively through Kizuna")
	interactive := f.Bool("interactive", false, "Prompt for connection details")
	dry := f.Bool("dry-run", false, "Preview the registry without writing")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *interactive {
		input := bufio.NewReader(c.in)
		prompt := func(value *string, label string) error {
			if *value != "" {
				return nil
			}
			var err error
			*value, err = promptLine(input, c.out, label)
			return err
		}
		for _, promptField := range []struct {
			value *string
			label string
		}{{kind, "Type (local/cloud): "}, {name, "Connection name: "},
			{provider, "Runtime or cloud protocol: "}, {endpoint, "Endpoint URL: "}} {
			if err := prompt(promptField.value, promptField.label); err != nil {
				return err
			}
		}
		if *kind == "cloud" || *dedicated {
			if err := prompt(keyEnv, "API key environment variable (Enter for none): "); err != nil {
				return err
			}
		}
	}
	if !connectionName.MatchString(*name) {
		return usageError("provide a connection name using letters, digits, dots, underscores or hyphens")
	}
	entry := object{"type": *kind, "provider": *provider, "endpoint": *endpoint}
	if *keyEnv != "" {
		entry["api_key_env"] = *keyEnv
	}
	if *dedicated {
		entry["dedicated"] = true
	}
	settings, err := parseConnection(entry)
	if err != nil {
		return err
	}
	entry["endpoint"] = settings.endpoint
	if *path == "" {
		*path = connectionsPath()
	}
	entries, snapshot, err := connectionRegistry(*path)
	if err != nil {
		return err
	}
	if _, exists := entries[*name]; exists {
		return fmt.Errorf("connection %q already exists", *name)
	}
	entries[*name] = entry
	doc := object{"connections": entries}
	if !*dry {
		if err := writeConfig(*path, doc, snapshot); err != nil {
			return err
		}
	}
	return writeJSON(c.out, doc)
}

func useLegacyConnect(args []string) bool {
	return slices.ContainsFunc(args, func(arg string) bool {
		flagName, _, _ := strings.Cut(arg, "=")
		return slices.Contains([]string{"--assign", "--fallback", "--context", "--legacy"}, flagName)
	})
}

func (c cli) registeredModels(path, selected string) error {
	if path == "" {
		path = connectionsPath()
	}
	entries, snapshot, err := connectionRegistry(path)
	if err != nil {
		return err
	}
	if snapshot == nil {
		return fmt.Errorf("connection registry %s does not exist; run kizuna connect --interactive", path)
	}
	if selected != "" && entries[selected] == nil {
		return fmt.Errorf("unknown connection %q", selected)
	}
	return writeJSON(c.out, object{"catalog": c.connectionCatalog(entries, selected)})
}

func (c cli) connectionCatalog(entries object, selected string) []object {
	catalog := []object{}
	for _, name := range keys(entries) {
		if selected != "" && name != selected {
			continue
		}
		settings, err := parseConnection(obj(entries[name]))
		if err != nil {
			catalog = append(catalog, object{"connection": name, "error": err.Error()})
			continue
		}
		var apiKey string
		if settings.keyEnv != "" {
			apiKey = os.Getenv(settings.keyEnv)
			if apiKey == "" {
				catalog = append(catalog, object{"connection": name, "error": "credential environment variable is not set"})
				continue
			}
		}
		row := object{"connection": name, "type": settings.kind, "provider": settings.provider}
		tags, err := discoverModels(c.ctx, settings.provider, settings.endpoint, settings.kind == "cloud", apiKey)
		if err != nil {
			row["error"] = err.Error()
		} else {
			slices.Sort(tags)
			row["models"] = slices.Compact(tags)
		}
		catalog = append(catalog, row)
	}
	return catalog
}
