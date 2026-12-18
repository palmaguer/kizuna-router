package kizuna

import "github.com/palmaguer/kizuna-router/internal/kizuna/mcp"

func (c cli) mcp(args []string) error {
	f := c.flags("mcp --policy FILE", "Serve operator-approved QA and Markdown tools over JSON-RPC stdio.")
	path := f.String("policy", "", "Absolute policy JSON file")
	if _, err := parseFlags(f, args, 0); err != nil {
		return err
	}
	return mcp.Serve(c.ctx, c.in, c.out, *path)
}
