package main

import (
	"context"
	"os"
	"os/signal"
	"syscall"

	"github.com/palmaguer/kizuna-router/internal/kizuna"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	os.Exit(kizuna.RunCLI(ctx, os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}
