/**
 * Small pure view-logic helpers with no Lit / DOM dependency, so they can be
 * unit-tested in the plain-node vitest environment (mirrors the integration's
 * `_pure.py`). Keep anything that touches `customElements` / rendering out.
 */

/**
 * Whether the media-only controls (the Media picker section, "Test music" and
 * "Test urgent notification" buttons) should be shown.
 *
 * False for a lights-only alarm (no media players configured, #22 / #46):
 * those controls are dead — `test_music` no-ops server-side and `test_urgent`
 * has no real speaker to name — so hiding them avoids confusing the user.
 */
export function showsMediaControls(players: readonly string[] | undefined): boolean {
  return !!players && players.length > 0;
}

/**
 * Folders with more items than this get a filter box in the media picker
 * (#29). Roughly what fits in the dialog without scrolling; below it the box
 * is just clutter.
 */
export const MEDIA_FILTER_MIN_ITEMS = 12;

/** Lower-case and strip accents, so "beyonce" finds "Beyoncé". */
function foldForSearch(text: string): string {
  return text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

/**
 * Items of the current media-picker folder whose title contains every word of
 * `query`, ignoring case and accents (#29). A blank query returns the items
 * unchanged. Filters only what the folder already returned: no extra calls.
 */
export function filterMediaItems<T extends { title: string }>(
  items: readonly T[],
  query: string,
): readonly T[] {
  const words = foldForSearch(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return items;
  return items.filter((item) => {
    const title = foldForSearch(item.title ?? "");
    return words.every((w) => title.includes(w));
  });
}
