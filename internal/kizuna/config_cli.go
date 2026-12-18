package kizuna

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"
)

func discoveryEndpoint(endpoint string, allowRemote bool) (*url.URL, error) {
	u, err := url.Parse(endpoint)
	if err != nil || u.Hostname() == "" || u.User != nil || u.ForceQuery || u.RawQuery != "" ||
		strings.Contains(endpoint, "#") || (u.Scheme != "http" && u.Scheme != "https") {
		return nil, errors.New("endpoint must be an HTTP(S) URL without credentials, query or fragment")
	}
	if port := u.Port(); port != "" {
		p, err := strconv.ParseUint(port, 10, 16)
		if err != nil || p == 0 {
			return nil, errors.New("invalid endpoint port")
		}
	}
	host := u.Hostname()
	if strings.EqualFold(host, "localhost") {
		port := u.Port()
		u.Host = "127.0.0.1"
		if port != "" {
			u.Host = net.JoinHostPort(u.Host, port)
		}
	}
	if !strings.EqualFold(host, "localhost") && !net.ParseIP(host).IsLoopback() && !allowRemote {
		return nil, errors.New("non-loopback endpoint requires --allow-remote")
	}
	return u, nil
}

func discover(ctx context.Context, provider, endpoint string, allowRemote bool) ([]string, error) {
	return discoverModels(ctx, provider, endpoint, allowRemote, "")
}

func discoverModels(ctx context.Context, provider, endpoint string, allowRemote bool, apiKey string) ([]string, error) {
	if provider == "lmstudio" {
		origin, err := localOrigin(endpoint)
		if err != nil {
			return nil, err
		}
		tags, err := (backend{origin: origin, kind: provider, token: apiKey}).tags(ctx)
		return keys(tags), err
	}
	u, err := discoveryEndpoint(endpoint, allowRemote)
	if err != nil {
		return nil, err
	}
	path, collection := "/models", "data"
	switch provider {
	case "ollama":
		path, collection = "/api/tags", "models"
	case "openai", "anthropic":
	default:
		return nil, errors.New("unknown discovery provider")
	}
	u.Path = strings.TrimRight(u.Path, "/") + path
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	if provider == "anthropic" {
		req.Header.Set("anthropic-version", "2023-06-01")
		if apiKey != "" {
			req.Header.Set("x-api-key", apiKey)
		}
	} else if apiKey != "" {
		req.Header.Set("Authorization", "Bearer "+apiKey)
	}
	res, err := localHTTP.Do(req)
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return nil, fmt.Errorf("model discovery returned HTTP %d; capabilities unknown", res.StatusCode)
	}
	raw, err := readLimited(res.Body, maxInput)
	if err != nil {
		return nil, err
	}
	body, err := decodeObject(raw)
	if err != nil {
		return nil, err
	}
	rows := arr(body[collection])
	if rows == nil {
		return nil, errors.New("unexpected model list; capabilities unknown")
	}
	tags := make([]string, 0, len(rows))
	for _, v := range rows {
		row := obj(v)
		tag := str(row["id"])
		if provider == "ollama" {
			value, ok := row["model"]
			if !ok {
				value = row["name"]
			}
			tag = str(value)
		}
		if tag == "" {
			return nil, errors.New("unexpected model list; capabilities unknown")
		}
		tags = append(tags, tag)
	}
	return tags, nil
}

func (c cli) configuration(cmd string, args []string) error {
	if cmd == "config" {
		if len(args) == 0 || slices.Contains([]string{"-h", "--help"}, args[0]) {
			fmt.Fprintln(c.out, "Usage: kizuna config {show,set-role} [options]\n\nShow saved assignments, or update a role.\nFor registered connections, run kizuna config set-role --registered --help.")
			return nil
		}
		cmd, args = args[0], args[1:]
		if cmd != "show" && cmd != "set-role" {
			return usageError("expected config show or set-role")
		}
	}
	if cmd == "set-role" && slices.Contains(args, "--registered") {
		return c.setRegisteredRole(args)
	}
	if cmd == "init" {
		return c.initConfig(args)
	}
	if cmd == "connect" {
		if useLegacyConnect(args) {
			return c.connect(args)
		}
		return c.registerConnection(args)
	}
	if cmd == "models" {
		f := c.flags("models [--registered | --provider NAME --endpoint URL] [options]", "List reported model IDs. Discovery does not verify capabilities.")
		provider := f.String("provider", "", "ollama, lmstudio, openai or anthropic")
		endpoint := f.String("endpoint", "", "Provider URL")
		remote := f.Bool("allow-remote", false, "Allow remote endpoint discovery")
		registered := f.Bool("registered", false, "List models from the connection registry")
		connection := f.String("connection", "", "Query one registered connection")
		path := f.String("config", "", "Absolute path to the connection registry")
		if _, err := parseFlags(f, args, 0); err != nil {
			return err
		}
		if *registered || *connection != "" {
			if *provider != "" || *endpoint != "" || *remote {
				return usageError("registered discovery uses the saved connection settings")
			}
			return c.registeredModels(*path, *connection)
		}
		if *path != "" {
			return usageError("--config requires --registered or --connection")
		}
		if *provider == "" || *endpoint == "" {
			return usageError("--provider and --endpoint are required")
		}
		tags, err := discover(c.ctx, *provider, *endpoint, *remote)
		if err != nil {
			return err
		}
		return writeJSON(c.out, object{"models": tags, "api_identity": "unverified", "capabilities": "unknown"})
	}
	usage := cmd
	if cmd != "refresh" {
		usage = "config " + cmd
	}
	f := c.flags(usage+" [options]", "Read the saved runtime configuration.")
	path := f.String("config", "", configHelp)
	var role, profile string
	var interactive, dry bool
	if cmd == "set-role" {
		f.Bool("registered", false, "Use registered connection routes (run --registered --help for options)")
		f.StringVar(&role, "role", "", "Role to update")
		f.StringVar(&profile, "profile", "", "Existing profile")
		f.BoolVar(&interactive, "interactive", false, "Prompt for a role and profile")
		f.BoolVar(&dry, "dry-run", false, "Preview without writing")
	}
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *path == "" {
		*path = configPath()
	}
	snapshot, err := snapshotConfig(*path)
	if err != nil {
		return err
	}
	doc, err := decodeObject(snapshot.raw)
	if err != nil {
		return err
	}
	s, err := parseSettings(doc)
	if err != nil {
		return err
	}
	if s.Routes != nil {
		if cmd == "show" {
			return writeJSON(c.out, doc)
		}
		return usageError("registered routes use models --registered for discovery and config set-role --registered for changes")
	}
	connection := obj(doc["connection"])
	switch cmd {
	case "show":
		selected := object{}
		for name, m := range s.Models {
			selected[name] = m.Tag
		}
		out := object{"roles": s.Roles, "profiles": selected}
		if connection != nil {
			out["connection"] = connection
		}
		return writeJSON(c.out, out)
	case "refresh":
		if connection == nil {
			return errors.New("refresh requires a named connection created by kizuna connect")
		}
		tags, err := discover(c.ctx, s.Kind, s.Endpoint, false)
		if err != nil {
			return err
		}
		slices.Sort(tags)
		tags = slices.Compact(tags)
		fallback := slices.Contains(tags, s.Fallback)
		assignments := object{}
		for _, role := range roles {
			tag := s.Models[s.Roles[role]].Tag
			present := slices.Contains(tags, tag)
			var effective any
			switch {
			case present:
				effective = tag
			case fallback:
				effective = s.Fallback
				fmt.Fprintf(c.err, "%s: %q is unavailable; will use fallback %q\n", role, tag, s.Fallback)
			default:
				fmt.Fprintf(c.err, "%s: %q is unavailable; request will stop\n", role, tag)
			}
			assignments[role] = object{"model": tag, "available": present, "effective": effective}
		}
		if !fallback {
			fmt.Fprintf(c.err, "General fallback %q is unavailable\n", s.Fallback)
		}
		return writeJSON(c.out, object{"connection": connection["name"], "endpoint": s.Endpoint, "models": tags,
			"roles": assignments, "fallback": object{"model": s.Fallback, "available": fallback}})
	default:
		if interactive {
			in := bufio.NewReader(c.in)
			role, err = promptLine(in, c.out, "Role (coordinator/architect/developer/qa/docs): ")
			if err == nil {
				profile, err = promptLine(in, c.out, "Existing profile: ")
			}
			if err != nil {
				return err
			}
		}
		previous := s.Roles[role]
		if previous == "" || s.Models[profile].Tag == "" {
			return errors.New("select an existing role and profile explicitly")
		}
		obj(doc["roles"])[role] = profile
		if _, err := parseSettings(doc); err != nil {
			return err
		}
		if !dry && previous != profile {
			if err := writeConfig(*path, doc, snapshot); err != nil {
				return err
			}
		}
		return writeJSON(c.out, object{"role": role, "from_profile": previous, "to_profile": profile, "changed": previous != profile, "dry_run": dry})
	}
}

func (c cli) connect(args []string) error {
	f := c.flags("connect --legacy [options]", "Create a single-provider runtime configuration.")
	f.Bool("legacy", false, "Use the single-provider setup flow")
	path := f.String("config", "", configHelp)
	name := f.String("name", "", "Connection name")
	kind := f.String("provider", "", "ollama or lmstudio")
	endpoint := f.String("endpoint", "", "Local HTTP origin")
	interactive := f.Bool("interactive", false, "Prompt for connection details and model selections")
	fallback := f.String("fallback", "", "Fallback model ID")
	context := f.Int("context", 4096, "Context per model")
	dry := f.Bool("dry-run", false, "Print configuration without writing")
	var assignments stringsFlag
	f.Var(&assignments, "assign", "ROLE=MODEL (one per role)")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	in := bufio.NewReader(c.in)
	var err error
	if *interactive {
		if len(assignments) != 0 || *fallback != "" {
			return usageError("use interactive prompts or --assign and --fallback")
		}
		for *kind == "" {
			value, err := promptLine(in, c.out, "Backend (Ollama/LM Studio) [Ollama]: ")
			if err != nil {
				return err
			}
			switch strings.ReplaceAll(strings.ToLower(value), " ", "") {
			case "", "ollama":
				*kind = "ollama"
			case "lmstudio":
				*kind = "lmstudio"
			default:
				fmt.Fprintln(c.err, "Choose Ollama or LM Studio.")
			}
		}
		if *name == "" {
			*name, err = promptLine(in, c.out, "Connection name: ")
			if err != nil {
				return err
			}
		}
		if *endpoint == "" {
			*endpoint, err = promptLine(in, c.out, "Endpoint URL: ")
			if err != nil {
				return err
			}
		}
	}
	if *kind == "" {
		*kind = "ollama"
	}
	if *kind != "ollama" && *kind != "lmstudio" || strings.TrimSpace(*name) == "" || *endpoint == "" || *context <= 0 {
		return usageError("provide a supported backend, connection name, endpoint, and positive context")
	}
	origin, err := localOrigin(*endpoint)
	if err != nil {
		return err
	}
	tags, err := discover(c.ctx, *kind, origin, false)
	if err != nil {
		return err
	}
	tags = slices.DeleteFunc(tags, func(tag string) bool { return !validTag(tag) })
	slices.Sort(tags)
	tags = slices.Compact(tags)
	if len(tags) == 0 {
		return errors.New("no eligible local models were discovered")
	}
	selected := object{}
	if *interactive {
		for i, tag := range tags {
			fmt.Fprintf(c.out, "%d. %s\n", i+1, tag)
		}
		choose := func(label string) (string, error) {
			for {
				value, err := promptLine(in, c.out, label+" (number or model ID): ")
				if err != nil {
					return "", err
				}
				if slices.Contains(tags, value) {
					return value, nil
				}
				if n, err := strconv.Atoi(value); err == nil && n > 0 && n <= len(tags) {
					return tags[n-1], nil
				}
				fmt.Fprintln(c.err, "Choose a listed model.")
			}
		}
		for _, role := range roles {
			selected[role], err = choose(role)
			if err != nil {
				return err
			}
		}
		*fallback, err = choose("General fallback")
		if err != nil {
			return err
		}
	} else {
		for _, a := range assignments {
			role, tag, ok := strings.Cut(a, "=")
			if !ok || !slices.Contains(roles, role) || selected[role] != nil {
				return usageError("use one --assign ROLE=MODEL per role")
			}
			selected[role] = tag
		}
		if len(selected) != len(roles) || *fallback == "" {
			return usageError("provide all five role assignments and --fallback")
		}
	}
	profiles := object{}
	modelIDs := []string{*fallback}
	for _, role := range roles {
		modelIDs = append(modelIDs, str(selected[role]))
	}
	for _, tag := range modelIDs {
		if !slices.Contains(tags, tag) {
			return fmt.Errorf("selected model was not listed: %s", tag)
		}
		lane := "heavy"
		if tag == selected["coordinator"] {
			lane = "light"
		}
		profiles[tag] = object{"type": *kind, "endpoint": origin, "model": tag, "weight": lane, "context": *context, "listed": true}
	}
	data := object{"connection": object{"name": strings.TrimSpace(*name), "fallback": *fallback},
		"providers": profiles, "roles": selected}
	if _, err := parseSettings(data); err != nil {
		return err
	}
	if !*dry {
		if *path == "" {
			*path = configPath()
		}
		if err := writeConfig(*path, data, nil); err != nil {
			return err
		}
	}
	return writeJSON(c.out, data)
}

func (c cli) initConfig(args []string) error {
	f := c.flags("init --config PATH [options]", "Create a runtime config from explicit model settings or interactive answers.")
	path := f.String("config", "", configHelp)
	provider := f.String("provider", "", "Provider type")
	endpoint := f.String("endpoint", "", "Provider URL")
	tag := f.String("model", "", "Model ID")
	lane := f.String("weight", "", "light or heavy")
	contextLength := f.Int("context", 0, "Explicit context length")
	interactive := f.Bool("interactive", false, "Prompt for model assignments")
	remote := f.Bool("allow-remote", false, "Allow an endpoint outside loopback")
	dry := f.Bool("dry-run", false, "Print configuration without writing")
	var assigned, rawEntries stringsFlag
	f.Var(&assigned, "role", "Assigned role (repeatable)")
	f.Var(&rawEntries, "entry", "Additional provider as a JSON object (repeatable)")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *path == "" {
		return usageError("--config is required")
	}
	var entries []object
	if *interactive {
		if *provider != "" || *endpoint != "" || *tag != "" || *lane != "" || len(assigned) != 0 || len(rawEntries) != 0 || *contextLength != 0 {
			return usageError("interactive mode cannot be combined with provider options")
		}
		in := bufio.NewReader(c.in)
		for {
			entry, again, err := c.promptProfile(in, *remote)
			if err != nil {
				return err
			}
			entries = append(entries, entry)
			if !again {
				break
			}
		}
	} else {
		if *provider != "" || *endpoint != "" || *tag != "" || *lane != "" || len(assigned) != 0 {
			list := make([]any, len(assigned))
			for i, role := range assigned {
				list[i] = role
			}
			var n any
			if *contextLength != 0 {
				n = *contextLength
			}
			entries = append(entries, object{"type": *provider, "endpoint": *endpoint, "model": *tag, "weight": *lane, "roles": list, "context": n})
		}
		for _, raw := range rawEntries {
			m, err := decodeObject([]byte(raw))
			if err != nil {
				return err
			}
			entries = append(entries, m)
		}
	}
	if len(entries) == 0 {
		return usageError("provide a model assignment or use --interactive")
	}
	profiles, assignments := object{}, object{}
	for i, entry := range entries {
		kind, lane := str(entry["type"]), str(entry["weight"])
		assigned := arr(entry["roles"])
		if !fields(entry, "type", "endpoint", "model", "weight", "roles", "context", "listed") ||
			!slices.Contains([]string{"ollama", "lmstudio", "openai", "anthropic"}, kind) ||
			(lane != "light" && lane != "heavy") || !nonblank(entry["model"]) || len(assigned) == 0 {
			return errors.New("invalid provider assignment")
		}
		if _, err := discoveryEndpoint(str(entry["endpoint"]), *remote); err != nil {
			return err
		}
		if entry["context"] != nil {
			if n, ok := integer(entry["context"]); !ok || n <= 0 {
				return errors.New("context must be a positive integer")
			}
		}
		name := "default"
		if i > 0 {
			name = fmt.Sprintf("provider%d", i+1)
		}
		for _, v := range assigned {
			role := str(v)
			if !slices.Contains(roles, role) || assignments[role] != nil {
				return errors.New("invalid role or a role is assigned more than once")
			}
			assignments[role] = name
		}
		profiles[name] = object{"type": kind, "endpoint": entry["endpoint"], "model": entry["model"],
			"weight": lane, "verified": false, "listed": entry["listed"] == true, "remote_opt_in": *remote, "context": entry["context"]}
	}
	result := object{"providers": profiles, "roles": assignments}
	if *dry {
		return writeJSON(c.out, result)
	}
	return writeConfig(*path, result, nil)
}

func (c cli) promptProfile(in *bufio.Reader, remote bool) (object, bool, error) {
	entry := object{}
	for _, prompt := range []struct{ field, label string }{
		{"type", "Provider (ollama/lmstudio/openai/anthropic): "}, {"endpoint", "Endpoint URL: "},
	} {
		v, err := promptLine(in, c.out, prompt.label)
		if err != nil {
			return nil, false, err
		}
		entry[prompt.field] = v
	}
	tags, err := discover(c.ctx, str(entry["type"]), str(entry["endpoint"]), remote)
	if err != nil {
		fmt.Fprintf(c.out, "Discovery unavailable: %v; manual ID is unverified\n", err)
	}
	for i, tag := range tags {
		fmt.Fprintf(c.out, "%d. %s\n", i+1, tag)
	}
	for _, prompt := range []struct{ field, label string }{
		{"model", "Model number or manual ID: "}, {"weight", "Weight (light/heavy): "},
		{"context", "Context length in tokens: "}, {"roles", "Roles (comma-separated): "},
	} {
		v, err := promptLine(in, c.out, prompt.label)
		if err != nil {
			return nil, false, err
		}
		entry[prompt.field] = v
	}
	if n, err := strconv.Atoi(str(entry["model"])); err == nil && n >= 1 && n <= len(tags) {
		entry["model"] = tags[n-1]
	}
	entry["listed"] = slices.Contains(tags, str(entry["model"]))
	entry["context"], err = strconv.Atoi(str(entry["context"]))
	if err != nil {
		return nil, false, err
	}
	var assigned []any
	for _, role := range strings.Split(str(entry["roles"]), ",") {
		assigned = append(assigned, strings.TrimSpace(role))
	}
	entry["roles"] = assigned
	again, err := promptLine(in, c.out, "Add another model? (y/N): ")
	return entry, strings.EqualFold(again, "y"), err
}
