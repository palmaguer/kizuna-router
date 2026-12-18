package kizuna

import (
	"bufio"
	"context"
	"embed"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
	"unicode/utf8"
)

//go:embed roles/*.md
var rolePrompts embed.FS

const configHelp = "Absolute path to runtime JSON (default: ~/.config/kizuna/runtime.json or absolute XDG_CONFIG_HOME)"
const stateHelp = "Runtime locks and pending markers live in ~/.local/state/yama-agents/."

type cli struct {
	ctx context.Context
	in  io.Reader
	out io.Writer
	err io.Writer
}

type usageError string

func (e usageError) Error() string { return string(e) }

type stringsFlag []string

func (s *stringsFlag) String() string { return strings.Join(*s, ", ") }
func (s *stringsFlag) Set(v string) error {
	*s = append(*s, v)
	return nil
}

func RunCLI(ctx context.Context, args []string, in io.Reader, out, stderr io.Writer) int {
	c := cli{ctx: ctx, in: in, out: out, err: stderr}
	code, err := c.run(args)
	if err == nil || errors.Is(err, flag.ErrHelp) {
		return code
	}
	fmt.Fprintf(stderr, "kizuna: %v\n", err)
	var invalid usageError
	if errors.As(err, &invalid) {
		return 2
	}
	if ctx.Err() != nil {
		return 130
	}
	if code != 0 {
		return code
	}
	return 1
}

func (c cli) run(args []string) (int, error) {
	if len(args) == 0 || slices.Contains([]string{"--help", "-h"}, args[0]) {
		_, err := fmt.Fprint(c.out, help)
		return 0, err
	}
	cmd, args := args[0], args[1:]
	switch cmd {
	case "help":
		if len(args) > 1 || len(args) == 1 && args[0] != "-h" && args[0] != "--help" {
			return 0, usageError("Usage: kizuna help")
		}
		_, err := fmt.Fprint(c.out, guide)
		return 0, err
	case "status", "switch", "run", "dispatch", "recover":
		return c.runtime(cmd, args)
	case "gateway":
		return 0, c.gateway(args)
	case "responses", "anthropic":
		return 0, c.bridgeCommand(cmd, args)
	case "qa":
		return c.qa(args)
	case "guarded-qa":
		return c.guardedQA(args)
	case "claude-run":
		return c.claudeRun(args)
	case "mcp":
		return 0, c.mcp(args)
	case "manual":
		return 0, c.manual(args)
	case "docs":
		return 0, c.docs(args)
	case "connect", "refresh", "init", "models", "config":
		return 0, c.configuration(cmd, args)
	case "opencode", "codex", "claude", "pi":
		return c.session(cmd, args)
	case "install", "uninstall":
		return 0, c.installation(cmd, args)
	default:
		return 0, usageError(fmt.Sprintf("Unknown command: %s\nUse kizuna --help.", cmd))
	}
}

func (c cli) flags(usage, description string) *flag.FlagSet {
	f := flag.NewFlagSet("", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Usage = func() {
		fmt.Fprintf(c.out, "Usage: kizuna %s\n\n%s\n", usage, description)
		f.SetOutput(c.out)
		f.PrintDefaults()
		f.SetOutput(io.Discard)
	}
	return f
}

func parseFlags(f *flag.FlagSet, args []string, positionals int) ([]string, error) {
	opts, rest := []string{}, []string{}
	for i := 0; i < len(args); i++ {
		token := args[i]
		if token == "--" {
			rest = append(rest, args[i+1:]...)
			break
		}
		if token == "-" || !strings.HasPrefix(token, "-") {
			rest = append(rest, token)
			continue
		}
		opts = append(opts, token)
		name, _, equals := strings.Cut(strings.TrimLeft(token, "-"), "=")
		if name == "h" || name == "help" {
			f.Usage()
			return nil, flag.ErrHelp
		}
		defined := f.Lookup(name)
		if defined == nil {
			return nil, usageError("unknown option: " + token)
		}
		isBool, _ := defined.Value.(interface{ IsBoolFlag() bool })
		_, value, _ := strings.Cut(token, "=")
		if !equals && (isBool == nil || !isBool.IsBoolFlag()) {
			if i+1 >= len(args) || strings.HasPrefix(args[i+1], "--") {
				return nil, usageError(token + " requires a value")
			}
			i++
			value = args[i]
			opts = append(opts, value)
		}
		switch name {
		case "config", "config-file", "destination", "template-catalog", "mcp-policy":
			if !filepath.IsAbs(value) {
				return nil, usageError("--" + name + " requires an explicit absolute path")
			}
		}
	}
	if err := f.Parse(opts); err != nil {
		return nil, usageError(err.Error())
	}
	if len(rest) != positionals {
		return nil, usageError(fmt.Sprintf("expected %d positional argument(s); use --help", positionals))
	}
	return rest, nil
}

func (c cli) runtime(cmd string, args []string) (int, error) {
	usage := cmd
	nargs := 0
	switch cmd {
	case "switch":
		usage, nargs = "switch PROFILE", 1
	case "run":
		usage, nargs = "run ROLE --input FILE", 1
	case "dispatch":
		usage, nargs = "dispatch REPORT --approve ACTION", 1
	case "recover":
		usage = "recover --confirm-idle"
	}
	f := c.flags(usage+" [options]", "Use the configured local models. "+stateHelp)
	config := f.String("config-file", "", configHelp)
	var memoryFloor runtimeMemoryFloor
	if cmd == "run" || cmd == "dispatch" || cmd == "status" {
		memoryFloor.addFlag(f)
	}
	var unload, prepare, noThink, confirm bool
	var input, approved string
	var contextFiles stringsFlag
	if cmd == "switch" || cmd == "run" || cmd == "dispatch" {
		f.BoolVar(&unload, "allow-unload", false, "Allow unload after confirming external clients are idle")
	}
	if cmd == "run" || cmd == "dispatch" {
		f.BoolVar(&prepare, "prepare", false, "Prepare the model before inference")
		f.BoolVar(&noThink, "no-think", false, "Disable thinking for this inference")
		f.Var(&contextFiles, "context", "Explicit UTF-8 context file (repeatable)")
	}
	switch cmd {
	case "run":
		f.StringVar(&input, "input", "", "UTF-8 task file or - for stdin")
	case "dispatch":
		f.StringVar(&approved, "approve", "", "architecture, development or documentation")
	case "recover":
		f.BoolVar(&confirm, "confirm-idle", false, "Confirm the backend is idle")
	}
	values, err := parseFlags(f, args, nargs)
	if err != nil {
		return 0, err
	}
	if cmd == "recover" && !confirm {
		return 0, usageError("--confirm-idle is required")
	}
	if cmd == "run" && input == "" || cmd == "dispatch" && approved == "" {
		return 0, usageError("--input or --approve is required; use --help")
	}
	if (cmd == "run" || cmd == "dispatch") && unload && !prepare {
		return 0, usageError("--allow-unload requires --prepare")
	}
	s, err := loadSettings(*config)
	if err != nil {
		return 0, err
	}
	if err := memoryFloor.apply(s); err != nil {
		return 0, err
	}
	controller := newController(s)
	if s.Routes != nil && cmd != "status" && cmd != "run" && cmd != "dispatch" {
		return 0, usageError("this command requires a single-provider runtime; use models --registered for discovery")
	}
	var result object
	var code int
	switch cmd {
	case "status":
		if s.Routes != nil {
			result = controller.routeStatus(c.ctx)
		} else {
			result, err = controller.status(c.ctx)
		}
	case "recover":
		result, err = controller.recover(c.ctx)
	case "switch":
		profile := values[0]
		if s.Models[profile].Tag == "" {
			profile = s.Roles[profile]
		}
		if profile == "" {
			return 0, fmt.Errorf("unknown role or profile: %s", values[0])
		}
		result, err = controller.switchModel(c.ctx, profile, unload)
	default:
		role := values[0]
		var task []byte
		switch {
		case cmd == "dispatch":
			report, readErr := readObject(values[0])
			if readErr != nil {
				return 0, readErr
			}
			role, task, err = approvedHandoff(report, approved, controller.light.Tag)
		case input == "-":
			task, err = readLimited(c.in, maxInput)
		default:
			task, err = readFile(input, maxInput)
		}
		if err != nil {
			return 0, err
		}
		if !slices.Contains(roles, role) {
			return 0, usageError("unknown role: " + role)
		}
		if !utf8.Valid(task) || strings.TrimSpace(string(task)) == "" {
			return 0, errors.New("task input must be nonempty UTF-8")
		}
		for _, file := range contextFiles {
			data, err := readFile(file, maxInput)
			if err != nil {
				return 0, err
			}
			if !utf8.Valid(data) {
				return 0, errors.New("context file is not UTF-8")
			}
			task = fmt.Appendf(task, "\n\n--- Context file: %s ---\n%s", filepath.Base(file), data)
			if len(task) > maxInput {
				return 0, errors.New("combined task/context exceeds 1 MiB")
			}
		}
		prompt, readErr := rolePrompts.ReadFile("roles/" + role + ".md")
		if readErr != nil {
			return 0, readErr
		}
		if s.Routes != nil {
			if noThink || prepare || unload {
				return 0, usageError("registered routing accepts only verified resident local models")
			}
			request := chatRequest{limit: 4096, messages: []any{
				object{"role": "system", "content": string(prompt)},
				object{"role": "user", "content": string(task)},
			}}
			var reply completion
			var selected routeModel
			var confirm confirmRoute
			if input != "-" {
				confirm = c.terminalRouteConfirmation()
			}
			reply, selected, err = controller.confirmedRoutes(c.ctx, role, request, confirm)
			if err == nil {
				result = object{"role": role, "requested_model": s.Models[role].Tag, "response_model": s.Models[role].Tag,
					"connection": selected.connection, "effective_model": selected.model.Tag,
					"finish_reason": reply.finish, "content": obj(reply.reply["message"])["content"]}
				if selected.source.kind == "local" {
					result["management"] = controller.residentManagement(selected)
				}
			}
		} else {
			result, err = controller.run(c.ctx, role, string(prompt), string(task), prepare, unload, noThink)
		}
		if result["finish_reason"] == "length" {
			code = 3
		}
	}
	if err != nil {
		return 0, err
	}
	return code, writeJSON(c.out, result)
}

func approvedHandoff(report object, action, tag string) (string, []byte, error) {
	target := map[string]string{"architecture": "architect", "development": "developer", "documentation": "docs"}[action]
	if target == "" {
		return "", nil, usageError("action is not dispatchable; QA and approval are operator actions")
	}
	if report["role"] != "coordinator" || report["requested_model"] != tag || report["response_model"] != tag ||
		report["finish_reason"] != "stop" || !validText(report["content"]) {
		return "", nil, errors.New("expected a completed report from the configured coordinator")
	}
	proposal, err := decodeObject([]byte(str(report["content"])))
	if err != nil {
		return "", nil, errors.New("invalid coordinator handoff: expected plain JSON")
	}
	for _, field := range []string{"phase", "next_action", "task", "reason"} {
		if !nonblank(proposal[field]) {
			return "", nil, errors.New("invalid coordinator handoff: missing or malformed fields")
		}
	}
	criteria := arr(proposal["acceptance_criteria"])
	if criteria == nil {
		return "", nil, errors.New("invalid coordinator handoff: expected acceptance criteria")
	}
	for _, v := range criteria {
		if !nonblank(v) {
			return "", nil, errors.New("invalid coordinator handoff: invalid acceptance criterion")
		}
	}
	if proposal["next_action"] != action {
		return "", nil, fmt.Errorf("approval does not match the coordinator proposal (%q)", proposal["next_action"])
	}
	var result strings.Builder
	err = writeJSON(&result, object{"phase": proposal["phase"], "task": proposal["task"], "acceptance_criteria": criteria})
	return target, []byte(strings.TrimSuffix(result.String(), "\n")), err
}

func (c cli) gateway(args []string) error {
	f := c.flags("gateway [options]", "Serve POST /v1/chat/completions on 127.0.0.1. "+stateHelp)
	path := f.String("config-file", "", configHelp)
	var memoryFloor runtimeMemoryFloor
	memoryFloor.addFlag(f)
	port := f.Int("port", 11435, "Loopback port")
	tokenEnv := f.String("token-env", "", "Environment variable with the gateway bearer token for registered routes")
	queue := f.Float64("queue-seconds", 2, "Maximum admission and lock wait in seconds")
	maxWaiters := f.Int("max-waiters", 32, "Maximum queued requests")
	unload := f.Bool("allow-unload", false, "Allow switching after confirming external clients are idle")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *port < 0 || *port > 65535 || !(*queue > 0 && *queue <= 60) || *maxWaiters < 1 || *maxWaiters > 1024 {
		return usageError("invalid port or gateway queue limits")
	}
	s, err := loadSettings(*path)
	if err != nil {
		return err
	}
	if err := memoryFloor.apply(s); err != nil {
		return err
	}
	g := &gateway{controller: newController(s), wait: time.Duration(*queue * float64(time.Second)),
		maxWaiters: *maxWaiters, unload: *unload, log: c.err}
	if s.Routes != nil {
		if !environmentName.MatchString(*tokenEnv) || len(os.Getenv(*tokenEnv)) < 32 {
			return usageError("registered gateway mode requires --token-env naming a bearer token of at least 32 characters")
		}
		g.token = os.Getenv(*tokenEnv)
	}
	server, _, done, err := startLocalServer(g, *port)
	if err != nil {
		return err
	}
	defer server.Close()
	select {
	case <-c.ctx.Done():
		return nil
	case err := <-done:
		return err
	}
}

func promptLine(in *bufio.Reader, out io.Writer, label string) (string, error) {
	fmt.Fprint(out, label)
	line, err := in.ReadString('\n')
	if errors.Is(err, io.EOF) && len(line) > 0 {
		err = nil
	}
	return strings.TrimSpace(line), err
}

func childExit(status int) int {
	if status < 0 {
		return min(255, 128-status)
	}
	return min(255, status)
}
