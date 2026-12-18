package kizuna

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
)

type routeModel struct {
	connection string
	source     connection
	model      model
	adopt      bool
	cold       coldLoadPlan
}

func readRoutes(doc object) (settings, error) {
	path := str(doc["connections_file"])
	s := settings{Raw: doc, Models: map[string]model{}, Roles: map[string]string{}, Routes: map[string][]routeModel{}}
	if !fields(doc, "connections_file", "routes") || !filepath.IsAbs(path) || obj(doc["routes"]) == nil {
		return s, errors.New("expected an absolute connections_file and a routes object")
	}
	registry, snapshot, err := connectionRegistry(path)
	if err != nil {
		return s, err
	}
	if snapshot == nil {
		return s, fmt.Errorf("connection registry %s does not exist", path)
	}
	for role, value := range obj(doc["routes"]) {
		entries := arr(value)
		if !slices.Contains(roles, role) || len(entries) == 0 {
			return s, fmt.Errorf("invalid route list for role %q", role)
		}
		context := 0
		seen := map[[2]string]bool{}
		for _, value := range entries {
			entry := obj(value)
			name, tag := str(entry["connection"]), str(entry["model"])
			size, ok := integer(entry["context"])
			key := [2]string{name, tag}
			if !fields(entry, "connection", "model", "context", "adopt_preloaded", "cold_load") || !ok || size <= 0 || !validTag(tag) || seen[key] || registry[name] == nil {
				return s, fmt.Errorf("invalid or duplicate route for %s", role)
			}
			source, err := parseConnection(obj(registry[name]))
			if err != nil {
				return s, err
			}
			adopt := source.kind == "local"
			if raw, exists := entry["adopt_preloaded"]; exists {
				var valid bool
				adopt, valid = raw.(bool)
				if !valid || adopt && source.kind != "local" {
					return s, fmt.Errorf("adopt_preloaded requires a boolean and a local model for %s", role)
				}
			}
			var cold coldLoadPlan
			if raw, exists := entry["cold_load"]; exists {
				cold, err = parseColdLoadPlan(raw, source, size)
				if err != nil {
					return s, fmt.Errorf("%s: %w", role, err)
				}
			}
			lane := "heavy"
			if role == "coordinator" {
				lane = "light"
			}
			seen[key] = true
			s.Routes[role] = append(s.Routes[role], routeModel{
				connection: name, source: source, model: model{tag, size, lane}, adopt: adopt, cold: cold,
			})
			if context == 0 || size < context {
				context = size
			}
		}
		s.Roles[role] = role
		s.Models[role] = model{"role-" + role, context, s.Routes[role][0].model.Lane}
	}
	if list := s.Routes["coordinator"]; len(list) > 0 && list[0].source.kind != "local" {
		return s, errors.New("the coordinator's primary route must be local")
	}
	return s, nil
}

func (c cli) setRegisteredRole(args []string) error {
	f := c.flags("config set-role --registered --role ROLE --model CONNECTION=MODEL [options]",
		"Assign a primary model and an ordered list of fallbacks from registered connections.")
	f.Bool("registered", false, "Use registered connections")
	path := f.String("config", "", configHelp)
	registry := f.String("connections", "", "Absolute path to connections.json")
	role := f.String("role", "", "Role to assign")
	primary := f.String("model", "", "Primary CONNECTION=MODEL")
	size := f.Int("context", 4096, "Context length to require for every model in this route")
	dry := f.Bool("dry-run", false, "Preview without writing")
	interactive := f.Bool("interactive", false, "Choose routes from the registered model catalog")
	noAdopt := f.Bool("no-adopt-preloaded", false, "Keep this role's models outside automatic adoption")
	var fallbacks, adoptions stringsFlag
	f.Var(&fallbacks, "fallback-route", "Additional CONNECTION=MODEL, in priority order (repeatable)")
	f.Var(&adoptions, "adopt-preloaded", "Explicitly adopt a local CONNECTION=MODEL (local routes already adopt by default)")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *noAdopt && len(adoptions) != 0 {
		return usageError("--no-adopt-preloaded cannot be combined with --adopt-preloaded")
	}
	if *path == "" {
		*path = configPath()
	}
	if *registry == "" {
		*registry = connectionsPath()
	}
	if *interactive {
		if *primary != "" || len(fallbacks) != 0 {
			return usageError("select routes interactively or supply --model and --fallback-route")
		}
		if !filepath.IsAbs(*registry) {
			return usageError("--connections requires an absolute registry path")
		}
		input := bufio.NewReader(c.in)
		if *role == "" {
			var err error
			*role, err = promptLine(input, c.out, "Role (coordinator/architect/developer/qa/docs): ")
			if err != nil {
				return err
			}
		}
		var err error
		*primary, fallbacks, err = c.chooseRegisteredModels(input, *registry, *role)
		if err != nil {
			return err
		}
	}

	if !slices.Contains(roles, *role) || *primary == "" || !filepath.IsAbs(*registry) {
		return usageError("provide --role, --model CONNECTION=MODEL and an absolute registry path")
	}
	snapshot, err := snapshotConfig(*path)
	doc := object{"connections_file": *registry, "routes": object{}}
	if err == nil {
		saved, err := decodeObject(snapshot.raw)
		if err != nil {
			return err
		}
		if obj(saved["routes"]) == nil {
			return errors.New("this file contains a legacy runtime; select a new --config path")
		}
		if str(saved["connections_file"]) != *registry {
			return errors.New("the runtime already uses a different connection registry")
		}
		doc = saved
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	specs := append([]string{*primary}, fallbacks...)
	for _, spec := range adoptions {
		if !slices.Contains(specs, spec) {
			return usageError("--adopt-preloaded must name a model assigned to this role")
		}
	}
	candidates := []any{}
	for _, spec := range specs {
		name, tag, ok := strings.Cut(spec, "=")
		if !ok {
			return usageError("use CONNECTION=MODEL for each route")
		}
		entry := object{"connection": name, "model": tag, "context": *size}
		if *noAdopt {
			entry["adopt_preloaded"] = false
		} else if slices.Contains(adoptions, spec) {
			entry["adopt_preloaded"] = true
		}
		candidates = append(candidates, entry)
	}
	obj(doc["routes"])[*role] = candidates
	if _, err := readRoutes(doc); err != nil {
		return err
	}
	if !*dry {
		if err := writeConfig(*path, doc, snapshot); err != nil {
			return err
		}
	}
	return writeJSON(c.out, doc)
}

func (c cli) chooseRegisteredModels(input *bufio.Reader, path, role string) (string, []string, error) {
	entries, snapshot, err := connectionRegistry(path)
	if err != nil {
		return "", nil, err
	}
	if snapshot == nil {
		return "", nil, errors.New("register providers with kizuna connect --interactive first")
	}
	var options []string
	for _, source := range c.connectionCatalog(entries, "") {
		name := str(source["connection"])
		if reason := str(source["error"]); reason != "" {
			fmt.Fprintf(c.out, "%s unavailable: %s\n", name, reason)
			continue
		}
		if role == "coordinator" && source["type"] == "cloud" {
			// Cloud models can be fallbacks but the coordinator must start local.
			fmt.Fprintf(c.out, "%s (fallback only)\n", name)
		} else {
			fmt.Fprintln(c.out, name)
		}
		list, _ := source["models"].([]string)
		for _, tag := range list {
			if validTag(tag) {
				options = append(options, name+"="+tag)
				fmt.Fprintf(c.out, "  %d. %s\n", len(options), tag)
			}
		}
	}
	if len(options) == 0 {
		return "", nil, errors.New("no registered connection returned usable models")
	}
	choose := func(label string, optional bool) (string, error) {
		for {
			line, err := promptLine(input, c.out, label)
			if err != nil || (line == "" && optional) {
				return "", err
			}
			n, err := strconv.Atoi(line)
			if err == nil && n > 0 && n <= len(options) {
				return options[n-1], nil
			}
			if slices.Contains(options, line) {
				return line, nil
			}
			fmt.Fprintln(c.err, "Choose a listed model.")
		}
	}
	primary, err := choose("Primary model: ", false)
	if err != nil {
		return "", nil, err
	}
	fallbacks := []string{}
	for {
		fallback, err := choose("Next fallback (Enter to finish): ", true)
		if err != nil || fallback == "" {
			return primary, fallbacks, err
		}
		if primary == fallback || slices.Contains(fallbacks, fallback) {
			fmt.Fprintln(c.err, "That model is already in this route.")
			continue
		}
		fallbacks = append(fallbacks, fallback)
	}
}
