package kizuna

import "syscall"

func sameStatTimes(a, b *syscall.Stat_t) bool {
	return a.Mtim == b.Mtim && a.Ctim == b.Ctim
}
