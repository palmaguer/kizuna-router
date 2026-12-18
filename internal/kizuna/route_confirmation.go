package kizuna

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"runtime"
	"strings"
)

type confirmRoute func(context.Context, routeUnavailable, *routeModel) string

func (c *controller) confirmedRoutes(ctx context.Context, role string, request chatRequest, confirm confirmRoute) (completion, routeModel, error) {
	for {
		result, selected, err := c.tryRoutes(ctx, role, request)
		var exhausted routeUnavailable
		if confirm == nil || !errors.As(err, &exhausted) {
			return result, selected, err
		}
		for {
			var offer *routeModel
			coordinator := c.Routes["coordinator"]
			if role != "coordinator" && len(coordinator) != 0 && coordinator[0].source.kind == "local" {
				candidate := coordinator[0]
				if ready, err := residentRoute(ctx, candidate); err == nil && ready.Identity != "" {
					offer = &candidate
				}
			}
			if ctx.Err() != nil {
				return completion{}, routeModel{}, ctx.Err()
			}
			switch confirm(ctx, exhausted, offer) {
			case "Reintentar":
				// Read provider state again on the next attempt.
			case "Usar el coordinador una vez":
				if offer == nil {
					return result, selected, exhausted
				}
				reply, err := c.inferRoute(ctx, *offer, request)
				var blocked blockedRoute
				if errors.As(err, &blocked) {
					exhausted.Attempts = append(exhausted.Attempts, routeFailure{offer.connection, offer.model.Tag, blocked.reason})
					continue
				}
				return reply, *offer, err
			default:
				return result, selected, exhausted
			}
			break
		}
	}
}

func (c cli) sessionRouteConfirmation() confirmRoute {
	if runtime.GOOS != "darwin" || !c.hasTerminal() {
		return nil
	}
	return func(ctx context.Context, failed routeUnavailable, coordinator *routeModel) string {
		message := failed.Error()
		alternative := ""
		if coordinator != nil {
			alternative = coordinator.connection + "/" + coordinator.model.Tag
		}
		out, err := exec.CommandContext(ctx, "/usr/bin/osascript", "-e", routeDialog, message, alternative).Output()
		if err != nil {
			return "Cancelar"
		}
		return strings.TrimSpace(string(out))
	}
}

func (c cli) hasTerminal() bool {
	input, ok := c.in.(*os.File)
	if !ok {
		return false
	}
	tty := exec.CommandContext(c.ctx, "/usr/bin/tty", "-s")
	tty.Stdin = input
	return tty.Run() == nil
}

func (c cli) terminalRouteConfirmation() confirmRoute {
	if !c.hasTerminal() {
		return nil
	}
	input := bufio.NewReader(c.in)
	return func(_ context.Context, failed routeUnavailable, coordinator *routeModel) string {
		fmt.Fprintln(c.err, failed.Error())
		fmt.Fprintln(c.err, "1. Reintentar")
		if coordinator != nil {
			fmt.Fprintf(c.err, "2. Usar el coordinador una vez (%s/%s)\n", coordinator.connection, coordinator.model.Tag)
		}
		fmt.Fprintln(c.err, "Enter. Cancelar")
		for {
			choice, err := promptLine(input, c.err, "> ")
			if err != nil || choice == "" {
				return "Cancelar"
			}
			if choice == "1" {
				return "Reintentar"
			}
			if choice == "2" && coordinator != nil {
				return "Usar el coordinador una vez"
			}
			fmt.Fprintln(c.err, "Elige una opción de la lista.")
		}
	}
}

const routeDialog = `
on run argv
	set summary to item 1 of argv
	set coordinator to item 2 of argv
	try
		if coordinator is "" then
			set choice to display dialog summary with title "Kizuna" buttons {"Cancelar", "Reintentar"} default button "Cancelar" cancel button "Cancelar" giving up after 60
		else
			set summary to summary & return & return & "Modelo del coordinador: " & coordinator
			set choice to display dialog summary with title "Kizuna" buttons {"Cancelar", "Reintentar", "Usar el coordinador una vez"} default button "Cancelar" cancel button "Cancelar" giving up after 60
		end if
		if gave up of choice then return "Cancelar"
		return button returned of choice
	on error number -128
		return "Cancelar"
	end try
end run
`
