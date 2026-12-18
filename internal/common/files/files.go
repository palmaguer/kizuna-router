package files

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"

	"github.com/palmaguer/kizuna-router/internal/common/jsondata"
)

func Digest(raw []byte) string { return fmt.Sprintf("%x", sha256.Sum256(raw)) }

func PrivateDirectory(dir string) error {
	info, err := os.Lstat(dir)
	if err != nil || !filepath.IsAbs(dir) || !info.IsDir() {
		return errors.New("destination must be an existing absolute non-symlink directory")
	}
	return nil
}

func ReadRegular(path string, max int64) ([]byte, error) {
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
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("expected a regular file: %s", path)
	}
	return jsondata.ReadLimited(f, max)
}

func SameSnapshot(a, b *syscall.Stat_t) bool {
	return a.Dev == b.Dev && a.Ino == b.Ino && a.Uid == b.Uid && a.Gid == b.Gid &&
		a.Nlink == b.Nlink && a.Mode == b.Mode && a.Size == b.Size && sameStatTimes(a, b)
}

// WriteJSONTemp writes and syncs a private temporary file beside path. The caller
// owns it on success and must remove it after publishing or abandoning it.
func WriteJSONTemp(path string, value any, prepare func(*os.File) error) (string, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return "", err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".kizuna-config-*")
	if err != nil {
		return "", err
	}
	if prepare != nil {
		err = prepare(tmp)
	}
	if err == nil {
		err = jsondata.WriteJSON(tmp, value)
	}
	if err == nil {
		err = tmp.Sync()
	}
	if err := errors.Join(err, tmp.Close()); err != nil {
		_ = os.Remove(tmp.Name())
		return "", err
	}
	return tmp.Name(), nil
}

// CreateJSON publishes a complete file without replacing an existing file.
func CreateJSON(path string, value any) error {
	tmp, err := WriteJSONTemp(path, value, nil)
	if err != nil {
		return err
	}
	defer os.Remove(tmp)
	return os.Link(tmp, path)
}
