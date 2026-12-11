import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/**
 * Layout regression guard for the media picker grid (#66).
 *
 * vitest runs without a browser here, so this can't measure layout. It pins
 * the rule instead: the grid fills the dialog's fixed height and each .tile
 * clips its overflow, so with the default `auto` rows a long folder shares the
 * height out between rows and squashes every tile into a blank strip (60 items
 * gave 26px tiles with 0px artwork and title in Chromium). Rows must be sized
 * to their content.
 */
const source = readFileSync(
  new URL("../src/media-browser.ts", import.meta.url),
  "utf8",
);

function ruleBody(selector: string): string {
  const match = source.match(new RegExp(`\\n\\s*${selector.replace(".", "\\.")} \\{([^}]*)\\}`));
  if (!match) throw new Error(`no ${selector} rule in media-browser.ts`);
  // Drop comments so a mention in prose can't satisfy the check.
  return match[1].replace(/\/\*[\s\S]*?\*\//g, "");
}

describe("media browser grid", () => {
  it("sizes rows to their content so tiles can't collapse", () => {
    expect(ruleBody(".grid")).toMatch(/grid-auto-rows:\s*max-content;/);
  });

  it("is the scrolling element that fills the dialog", () => {
    const grid = ruleBody(".grid");
    expect(grid).toMatch(/overflow-y:\s*auto;/);
    expect(grid).toMatch(/flex:\s*1;/);
  });
});
