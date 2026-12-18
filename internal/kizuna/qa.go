package kizuna

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"

	"github.com/palmaguer/kizuna-router/internal/kizuna/approved"
)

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
	argv, err := approved.ParseArgv(entry["argv"])
	if err != nil {
		return 0, err
	}
	timeout, err := approved.ParseTimeout(entry["timeout"], 300)
	if err != nil {
		return 0, err
	}
	result, err := approved.Run(c.ctx, dir, check, argv, timeout, nil)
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
	check, err := approved.ParseCheck(obj(obj(doc["checks"])[name]), false)
	if err != nil {
		return 2, err
	}
	fmt.Fprintln(c.err, notice)
	result, err := approved.Run(c.ctx, *root, name, check.Args, check.Timeout, nil)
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
