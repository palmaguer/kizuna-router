package approved

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"unicode/utf8"

	commonfiles "github.com/palmaguer/kizuna-router/internal/common/files"
	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
)

var hunkHeader = regexp.MustCompile(`^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: [^\n]*)?\n$`)
var ErrStalePreimage = errors.New("stale preimage or incorrect data.Digest")

type Patch struct {
	Path string
	Hash string
	Diff string
}

func MarkdownTarget(root, name string) (string, os.FileInfo, error) {
	var info os.FileInfo
	if err := commonfiles.PrivateDirectory(root); err != nil {
		return "", nil, err
	}
	if !strings.HasSuffix(name, ".md") || strings.ContainsAny(name, "\\\x00") {
		return "", nil, errors.New("approval must be a relative Markdown path without traversal")
	}
	path := root
	for _, part := range strings.Split(name, "/") {
		if part == "" || part == "." || part == ".." {
			return "", nil, errors.New("approval must be a relative Markdown path without traversal")
		}
		path = filepath.Join(path, part)
		var err error
		info, err = os.Lstat(path)
		if err != nil {
			return "", nil, err
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return "", nil, errors.New("symlinks are not allowed")
		}
	}
	if !info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1 {
		return "", nil, errors.New("target must be an existing regular file with one link")
	}
	return path, info, nil
}

func ApplyMarkdown(root string, patch Patch, apply bool) (string, error) {
	path, info, err := MarkdownTarget(root, patch.Path)
	if err != nil {
		return "", err
	}
	raw, err := commonfiles.ReadRegular(path, jsondata.MaxReply)
	if err != nil {
		return "", err
	}
	if commonfiles.Digest(raw) != patch.Hash {
		return "", ErrStalePreimage
	}
	if !utf8.Valid(raw) || !utf8.ValidString(patch.Diff) {
		return "", errors.New("invalid patch encoding")
	}
	old, lines := diffLines(string(raw)), diffLines(patch.Diff)
	if len(lines) < 3 || lines[0] != "--- a/"+patch.Path+"\n" || lines[1] != "+++ b/"+patch.Path+"\n" {
		return "", errors.New("patch must name exactly the approved file")
	}
	output := []string{}
	position := 0
	for i := 2; i < len(lines); {
		m := hunkHeader.FindStringSubmatch(lines[i])
		if m == nil {
			return "", errors.New("malformed patch or multiple files")
		}
		ranges := [4]int{0, 1, 0, 1}
		for k, value := range m[1:] {
			if value != "" {
				n, err := strconv.Atoi(value)
				if err != nil {
					return "", err
				}
				ranges[k] = n
			}
		}
		start, count, newStart, newCount := ranges[0], ranges[1], ranges[2], ranges[3]
		if count != 0 {
			start--
		}
		if start < position || start > len(old) {
			return "", errors.New("invalid hunk position")
		}
		output = append(output, old[position:start]...)
		position = start
		expect := len(output)
		if newCount != 0 {
			expect++
		}
		if newStart != expect {
			return "", errors.New("invalid new hunk position")
		}
		i++
		removed, added := 0, 0
		for i < len(lines) && strings.ContainsRune(" +-", rune(lines[i][0])) {
			line := lines[i]
			i++
			if !strings.HasSuffix(line, "\n") {
				return "", errors.New("incomplete patch line")
			}
			if line[0] != '+' {
				if position >= len(old) || old[position] != line[1:] {
					return "", errors.New("stale hunk")
				}
				position++
				removed++
			}
			if line[0] != '-' {
				output = append(output, line[1:])
				added++
			}
		}
		if removed != count || added != newCount {
			return "", errors.New("hunk count mismatch")
		}
	}
	if !apply {
		return "PREVIEW (no changes):\n" + patch.Diff, nil
	}
	output = append(output, old[position:]...)
	tmp, err := os.CreateTemp(filepath.Dir(path), ".operator-doc-*")
	if err != nil {
		return "", err
	}
	defer os.Remove(tmp.Name())
	_, err = tmp.WriteString(strings.Join(output, ""))
	if err == nil {
		err = tmp.Chmod(info.Mode().Perm())
	}
	if err == nil {
		err = tmp.Sync()
	}
	if err := errors.Join(err, tmp.Close()); err != nil {
		return "", err
	}
	_, current, err := MarkdownTarget(root, patch.Path)
	if err != nil {
		return "", err
	}
	currentBytes, err := commonfiles.ReadRegular(path, jsondata.MaxReply)
	if err != nil {
		return "", err
	}
	if !commonfiles.SameSnapshot(current.Sys().(*syscall.Stat_t), info.Sys().(*syscall.Stat_t)) || !bytes.Equal(currentBytes, raw) {
		return "", errors.New("target changed during preparation")
	}
	if err := os.Rename(tmp.Name(), path); err != nil {
		return "", err
	}
	return "APPLIED " + patch.Path + "\n", nil
}

func diffLines(s string) []string {
	lines := strings.SplitAfter(s, "\n")
	if lines[len(lines)-1] == "" {
		return lines[:len(lines)-1]
	}
	return lines
}
