import { getDefaultNormalizer } from "@testing-library/react";

// Match the browser's locale and Testing Library's whitespace normalization.
// In Polish, thousands are grouped with a non-breaking space.
export function displayedNumber(value: number) {
  return getDefaultNormalizer()(value.toLocaleString());
}
