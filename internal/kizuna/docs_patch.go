package kizuna

import (
	"fmt"
	"path/filepath"

	"github.com/palmaguer/kizuna-router/internal/kizuna/approved"
)

func (c cli) docs(args []string) error {
	f := c.flags("docs --workspace DIR --patch FILE --approve FILE --preimage-sha256 HASH [--apply]", "Preview or apply one approved Markdown diff.")
	dir := f.String("workspace", "", "Workspace directory")
	diff := f.String("patch", "", "Unified diff file")
	name := f.String("approve", "", "Approved relative Markdown path")
	hash := f.String("preimage-sha256", "", "SHA-256 of the reviewed file")
	apply := f.Bool("apply", false, "Apply the reviewed diff")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	if *dir == "" || *diff == "" || *name == "" || *hash == "" {
		return usageError("--workspace, --patch, --approve and --preimage-sha256 are required")
	}
	root, err := filepath.Abs(*dir)
	if err != nil {
		return err
	}
	raw, err := readFile(*diff, maxReply)
	if err != nil {
		return err
	}
	report, err := approved.ApplyMarkdown(root, approved.Patch{Path: *name, Hash: *hash, Diff: string(raw)}, *apply)
	if err != nil {
		return err
	}
	_, err = fmt.Fprint(c.out, report)
	return err
}
