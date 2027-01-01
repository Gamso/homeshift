import { describe, expect, it } from "vitest";
import { cardStyles } from "../src/components/homeshift-card.styles";

/** Properties a browser animates without laying out the page again. */
const CHEAP = new Set(["transform", "opacity"]);

describe("looping animations", () => {
  it("only move the particles with transform and opacity", () => {
    const css = cardStyles.cssText;
    for (const name of ["rise", "fall", "breeze"]) {
      const body = new RegExp(`@keyframes ${name} \\{((?:[^{}]*\\{[^{}]*\\})*)`).exec(css)?.[1];
      expect(body, name).toBeTruthy();
      const properties = [...body!.matchAll(/([a-z-]+)\s*:/g)].map((match) => match[1]);
      expect(properties.length, name).toBeGreaterThan(0);
      expect(properties.filter((property) => !CHEAP.has(property)), name).toEqual([]);
    }
  });
});
