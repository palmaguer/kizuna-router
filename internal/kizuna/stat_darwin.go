package kizuna

import "syscall"

func sameStatTimes(a, b *syscall.Stat_t) bool {
	return a.Mtimespec == b.Mtimespec && a.Ctimespec == b.Ctimespec
}
