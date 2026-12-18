// Package avalanche contains the shared OpenCode agent configuration.
package avalanche

import _ "embed"

// Config is the shared OpenCode configuration used by the Kizuna adapter.
//
//go:embed opencode.json
var Config []byte
