package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestInspectMCPConfigDetectsPlaceholdersAndValidatesCommands(t *testing.T) {
	dir := t.TempDir()
	bad := `{"servers":[{"name":"hc","command":"/ABSOLUTE/PATH/TO/VENV/bin/python","args":["-m","aria_healthcare.server"],"enabled":true}]}`
	if err := os.WriteFile(filepath.Join(dir, "mcp.json"), []byte(bad), 0o600); err != nil {
		t.Fatal(err)
	}
	report, err := inspectMCPConfig(dir)
	if err == nil {
		t.Fatal("expected error for placeholder command")
	}
	if report["status"] != "failed" {
		t.Fatalf("unexpected status: %#v", report)
	}

	good := `{"servers":[{"name":"sh","command":"go","args":["version"],"enabled":true}]}`
	if err := os.WriteFile(filepath.Join(dir, "mcp.json"), []byte(good), 0o600); err != nil {
		t.Fatal(err)
	}
	report, err = inspectMCPConfig(dir)
	if err != nil {
		t.Fatalf("expected valid command to pass, got %v (%#v)", err, report)
	}
	if report["status"] != "passed" {
		t.Fatalf("unexpected status: %#v", report)
	}
}
