// aria-plugins installs verified local release bundles and registers MCP safely.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/artheras/aria-plugins/packages/distribution"
	"github.com/artheras/aria-plugins/packages/sdk"
)

func emit(value any) {
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetIndent("", "  ")
	_ = encoder.Encode(value)
}

type limitedBuffer struct{ bytes.Buffer }

func (b *limitedBuffer) Write(p []byte) (int, error) {
	if b.Len()+len(p) > 1<<20 {
		return 0, errors.New("MCP output exceeds limit")
	}
	return b.Buffer.Write(p)
}
func doctor(directory string) error {
	i, err := distribution.ReadInstallation(directory)
	if err != nil {
		return err
	}
	for _, key := range i.Manifest.RequiredEnv {
		if os.Getenv(key) == "" {
			return fmt.Errorf("missing environment variable %s", key)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, i.Binary)
	cmd.Stdin = strings.NewReader("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2024-11-05\",\"capabilities\":{},\"clientInfo\":{\"name\":\"aria-plugins-doctor\",\"version\":\"" + sdk.Version + "\"}}}\n{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\"}\n{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"commerce_catalog\",\"arguments\":{}}}\n")
	var stdout limitedBuffer
	cmd.Stdout = &stdout
	cmd.Stderr = io.Discard
	if err = cmd.Run(); err != nil {
		return errors.New("MCP bridge failed to start; check its environment and platform")
	}
	decoder := json.NewDecoder(bytes.NewReader(stdout.Bytes()))
	seen := map[int]bool{}
	for decoder.More() {
		var response struct {
			ID     int             `json:"id"`
			Error  json.RawMessage `json:"error"`
			Result struct {
				IsError bool `json:"isError"`
				Tools   []struct {
					Name string `json:"name"`
				} `json:"tools"`
			} `json:"result"`
		}
		if decoder.Decode(&response) != nil || len(response.Error) > 0 || response.Result.IsError {
			return errors.New("MCP/service check failed; check the service URL, credential and Cloud Run identity")
		}
		if response.ID == 2 {
			tools := map[string]bool{}
			for _, tool := range response.Result.Tools {
				tools[tool.Name] = true
			}
			if len(tools) != 3 || !tools["commerce_catalog"] || !tools["commerce_draft_order"] || !tools["commerce_get_order"] {
				return errors.New("unexpected MCP tool contract")
			}
		}
		seen[response.ID] = true
	}
	if !seen[1] || !seen[2] || !seen[3] {
		return errors.New("incomplete MCP check")
	}
	emit(map[string]any{"status": "passed", "version": i.Manifest.Version, "checks": []string{"installation marker", "required environment present", "MCP initialization", "three-tool discovery", "read-only catalogue call"}, "payment_actions_exposed": false})
	return nil
}

type mcpServerEntry struct {
	Name    string   `json:"name"`
	Command string   `json:"command"`
	Args    []string `json:"args"`
	Enabled *bool    `json:"enabled"`
}

func inspectMCPConfig(pluginDir string) (map[string]any, error) {
	raw, err := os.ReadFile(filepath.Join(pluginDir, "mcp.json"))
	if err != nil {
		return nil, fmt.Errorf("read mcp.json: %w", err)
	}
	var cfg struct {
		Servers []mcpServerEntry `json:"servers"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return nil, fmt.Errorf("parse mcp.json: %w", err)
	}
	if len(cfg.Servers) == 0 {
		return nil, errors.New("mcp.json defines no servers")
	}
	results := make([]map[string]any, 0, len(cfg.Servers))
	allOK := true
	for _, srv := range cfg.Servers {
		enabled := srv.Enabled == nil || *srv.Enabled
		var issues []string
		if strings.Contains(srv.Command, "/ABSOLUTE/PATH/TO/") {
			issues = append(issues, "command contains unreplaced /ABSOLUTE/PATH/TO/ placeholder")
		}
		for _, arg := range srv.Args {
			if strings.Contains(arg, "/ABSOLUTE/PATH/TO/") {
				issues = append(issues, "args contains unreplaced /ABSOLUTE/PATH/TO/ placeholder: "+arg)
			}
		}
		if strings.TrimSpace(srv.Command) == "" {
			issues = append(issues, "missing command")
		} else if !strings.Contains(srv.Command, "/ABSOLUTE/PATH/TO/") {
			if filepath.IsAbs(srv.Command) || strings.ContainsRune(srv.Command, filepath.Separator) {
				if info, statErr := os.Stat(srv.Command); statErr != nil || info.IsDir() {
					issues = append(issues, "command binary not found at path: "+srv.Command)
				}
			} else if _, lookErr := exec.LookPath(srv.Command); lookErr != nil {
				issues = append(issues, "command not found on PATH: "+srv.Command)
			}
		}
		ok := len(issues) == 0
		if enabled && !ok {
			allOK = false
		}
		results = append(results, map[string]any{
			"name":    srv.Name,
			"command": srv.Command,
			"enabled": enabled,
			"ok":      ok,
			"issues":  issues,
		})
	}
	status := "passed"
	if !allOK {
		status = "failed"
	}
	report := map[string]any{
		"status":     status,
		"plugin_dir": pluginDir,
		"servers":    results,
	}
	if !allOK {
		return report, errors.New("one or more enabled MCP servers failed preflight checks")
	}
	return report, nil
}

func doctorMCP(pluginDir string) error {
	report, err := inspectMCPConfig(pluginDir)
	if report != nil {
		emit(report)
	}
	return err
}

func run(args []string) error {
	if len(args) == 0 {
		return errors.New("usage: aria-plugins install|configure|config|doctor|doctor-mcp|uninstall|version")
	}
	if args[0] == "version" {
		emit(map[string]string{"version": sdk.Version, "contract_version": sdk.ContractVersion})
		return nil
	}
	flags := flag.NewFlagSet(args[0], flag.ContinueOnError)
	archive := flags.String("archive", "", "downloaded versioned ZIP bundle")
	checksum := flags.String("sha256", "", "published lowercase SHA-256 digest")
	directory := flags.String("dir", "", "installation destination, or installed version directory")
	config := flags.String("config", "", "explicit Aria mcp_servers.json path")
	client := flags.String("client", "aria", "native configuration client: codex, claude-code or aria")
	binary := flags.String("binary", "", "absolute MCP binary path for config output")
	replace := flags.Bool("replace", false, "replace the existing Commerce entry after backing up configuration")
	if err := flags.Parse(args[1:]); err != nil {
		return err
	}
	if flags.NArg() != 0 || (*directory == "" && args[0] != "config") {
		return errors.New("provide --dir and no positional arguments")
	}
	switch args[0] {
	case "config":
		if *config != "" {
			return errors.New("config prints a native snippet; it does not replace an existing client file")
		}
		path := *binary
		if path == "" {
			i, err := distribution.ReadInstallation(*directory)
			if err != nil {
				return err
			}
			path = i.Binary
		}
		data, err := distribution.ClientConfig(*client, path)
		if err != nil {
			return err
		}
		_, err = os.Stdout.Write(data)
		return err
	case "install":
		// Existing Aria state is touched only when the user supplies its exact
		// --config path. A failed registration leaves no half-installed version.
		i, err := distribution.InstallAndRegister(*archive, *checksum, *directory, *config, *replace)
		if err != nil {
			return err
		}
		emit(i)
		return nil
	case "configure":
		if *config == "" {
			return errors.New("provide the explicit --config path")
		}
		i, err := distribution.ReadInstallation(*directory)
		if err != nil {
			return err
		}
		if err = distribution.WriteConfig(*config, i.Binary, *replace); err != nil {
			return err
		}
		emit(map[string]any{"configured": true, "config": *config, "restart_aria_required": true})
		return nil
	case "doctor":
		return doctor(*directory)
	case "doctor-mcp":
		return doctorMCP(*directory)
	case "uninstall":
		i, err := distribution.ReadInstallation(*directory)
		if err != nil {
			return err
		}
		if err = os.RemoveAll(i.Directory); err != nil {
			return err
		}
		emit(map[string]any{"removed": i.Directory, "mcp_config_preserved": true, "note": "Remove or disable the Commerce entry in your MCP configuration; skills and order data are preserved."})
		return nil
	default:
		return errors.New("unknown command")
	}
}
func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err.Error())
		os.Exit(1)
	}
}
