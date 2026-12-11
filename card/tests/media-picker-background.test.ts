import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/**
 * The media picker must use HA's dialog surface colour, not the card colour
 * (#19). Themes with see-through cards set --card-background-color to a
 * translucent value and keep dialogs solid through
 * --ha-dialog-surface-background, so a picker painted with the card colour
 * let the settings view show through. vitest runs without a browser here, so
 * this pins the rule rather than measuring it.
 */
function ruleBody(file: string, selector: string): string {
  const source = readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8");
  const escaped = selector.replace(/[.:]/g, "\\$&");
  const match = source.match(new RegExp(`\\n\\s*${escaped} \\{([^}]*)\\}`));
  if (!match) throw new Error(`no ${selector} rule in ${file}`);
  return match[1].replace(/\/\*[\s\S]*?\*\//g, "");
}

const DIALOG_SURFACE =
  /background:\s*var\(\s*--ha-dialog-surface-background,\s*var\(--mdc-theme-surface,\s*var\(--card-background-color/;

describe("media picker background", () => {
  it("settings view modal uses HA's dialog surface first", () => {
    expect(ruleBody("settings-view.ts", ".modal")).toMatch(DIALOG_SURFACE);
  });

  it("media browser host uses HA's dialog surface first", () => {
    expect(ruleBody("media-browser.ts", ":host")).toMatch(DIALOG_SURFACE);
  });
});
