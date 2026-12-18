package kizuna

import (
	"encoding/json"
	"io"
	"os"
	"sort"

	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
)

type object = map[string]any

const maxInput = jsondata.MaxInput
const maxReply = jsondata.MaxReply

func readFile(path string, limit int64) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return readLimited(f, limit)
}

func readObject(path string) (object, error) {
	raw, err := readFile(path, maxInput)
	if err != nil {
		return nil, err
	}
	return decodeObject(raw)
}

func integer(v any) (int, bool) {
	switch n := v.(type) {
	case int:
		return n, true
	case json.Number:
		x, err := n.Int64()
		return int(x), err == nil && int64(int(x)) == x
	default:
		return 0, false
	}
}

func keys[T any](m map[string]T) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

func decode(raw []byte) (any, error)                       { return jsondata.Decode(raw) }
func decodeObject(raw []byte) (object, error)              { return jsondata.DecodeObject(raw) }
func readLimited(r io.Reader, limit int64) ([]byte, error) { return jsondata.ReadLimited(r, limit) }
func writeJSON(w io.Writer, value any) error               { return jsondata.WriteJSON(w, value) }
func obj(v any) object                                     { return jsondata.AsObject(v) }
func str(v any) string                                     { return jsondata.AsString(v) }
func arr(v any) []any                                      { return jsondata.AsArray(v) }
func fields(m object, allowed ...string) bool              { return jsondata.HasOnlyFields(m, allowed...) }
func uid(prefix string) string                             { return jsondata.NewID(prefix) }
func validText(v any) bool                                 { return jsondata.IsString(v) }
func nonblank(v any) bool                                  { return jsondata.Nonblank(v) }
