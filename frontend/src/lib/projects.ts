/** What a selector of projects says when there are more than it lists. */
export function projectsCut(
  page: { items: unknown[]; total: number } | undefined,
): string | undefined {
  return page && page.total > page.items.length
    ? `Only the ${page.items.length} most recently updated projects are listed.`
    : undefined;
}
