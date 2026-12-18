package mcp

import (
	"errors"
	"regexp"
	"strings"
	"unicode/utf8"

	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
	"github.com/palmaguer/kizuna-router/internal/kizuna/approved"
)

var planCheckbox = regexp.MustCompile(`^(?:[-+*]|[0-9]+[.)])[ \t]+\[([ xX])\][ \t]+(.+)$`)
var planNote = regexp.MustCompile(`(?i)^(?:(?:[-+*]|[0-9]+[.)])[ \t]+)?(?:\*\*)?(depends on|dependencies|evidence|checks|blockers|next)(?:\*\*)?:(?:\*\*)?[ \t]*(.+)$`)

func planStatus(workspace, name string) (object, error) {
	if !strings.HasPrefix(name, "docs/plans/") {
		return nil, errors.New("plan path must be relative to the workspace under docs/plans/")
	}
	path, _, err := approved.MarkdownTarget(workspace, name)
	if err != nil {
		return nil, err
	}
	raw, err := commonfiles.ReadRegular(path, jsondata.MaxInput)
	if err != nil {
		return nil, err
	}
	if !utf8.Valid(raw) {
		return nil, errors.New("plan must be UTF-8 Markdown")
	}
	markdown := string(raw)
	openTasks, completedTasks, notes := []object{}, []object{}, []object{}
	var fence string
	for i, line := range strings.Split(markdown, "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "```") || strings.HasPrefix(line, "~~~") {
			rest := strings.TrimLeft(line, line[:1])
			marker := line[:len(line)-len(rest)]
			if fence == "" {
				fence = marker
			} else if strings.HasPrefix(marker, fence) && strings.TrimSpace(rest) == "" {
				fence = ""
			}
			continue
		}
		if fence != "" {
			continue
		}
		if match := planCheckbox.FindStringSubmatch(line); match != nil {
			task := object{"line": i + 1, "text": match[2]}
			if match[1] == " " {
				openTasks = append(openTasks, task)
			} else {
				completedTasks = append(completedTasks, task)
			}
		}
		if match := planNote.FindStringSubmatch(line); match != nil {
			notes = append(notes, object{"line": i + 1, "kind": strings.ToLower(match[1]), "text": match[2]})
		}
	}
	return object{"path": name, "open_tasks": openTasks, "completed_tasks": completedTasks,
		"recorded_notes": notes, "markdown": markdown}, nil
}
