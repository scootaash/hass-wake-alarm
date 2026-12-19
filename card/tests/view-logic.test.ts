import { describe, expect, it } from "vitest";
import { filterMediaItems, showsMediaControls, skipNextLabel } from "../src/view-logic";

describe("showsMediaControls", () => {
  it("is true when at least one media player is configured", () => {
    expect(showsMediaControls(["media_player.bedroom"])).toBe(true);
    expect(
      showsMediaControls(["media_player.a", "media_player.b"]),
    ).toBe(true);
  });

  it("is false for a lights-only alarm (no players)", () => {
    expect(showsMediaControls([])).toBe(false);
  });

  it("is false when players is undefined", () => {
    expect(showsMediaControls(undefined)).toBe(false);
  });
});

describe("filterMediaItems (#29)", () => {
  const items = [
    { title: "Beyoncé" },
    { title: "The Beatles" },
    { title: "Beach House" },
    { title: "Radio 4 Extra" },
  ];
  const titles = (q: string) => filterMediaItems(items, q).map((i) => i.title);

  it("returns everything for a blank query", () => {
    expect(filterMediaItems(items, "")).toBe(items);
    expect(filterMediaItems(items, "   ")).toBe(items);
  });

  it("matches a substring anywhere in the title, ignoring case", () => {
    expect(titles("BEA")).toEqual(["The Beatles", "Beach House"]);
    expect(titles("house")).toEqual(["Beach House"]);
  });

  it("ignores accents in either direction", () => {
    expect(titles("beyonce")).toEqual(["Beyoncé"]);
    expect(titles("Beyoncé")).toEqual(["Beyoncé"]);
  });

  it("needs every word, in any order", () => {
    expect(titles("extra radio")).toEqual(["Radio 4 Extra"]);
    expect(titles("radio beatles")).toEqual([]);
  });

  it("tolerates an item without a title", () => {
    const odd = [{ title: undefined as unknown as string }, { title: "Jazz" }];
    expect(filterMediaItems(odd, "jazz")).toEqual([{ title: "Jazz" }]);
  });
});

describe("skipNextLabel", () => {
  it("says what the toggle does while off", () => {
    expect(skipNextLabel(false, null)).toBe("Skip next alarm");
  });

  it("names the skipped day while on", () => {
    expect(skipNextLabel(true, "2026-05-09", "en-GB")).toBe("Skipping Sat 9 May");
  });

  it("falls back when the date is missing or malformed", () => {
    expect(skipNextLabel(true, undefined)).toBe("Skipping next alarm");
    expect(skipNextLabel(true, "soon")).toBe("Skipping next alarm");
  });
});
