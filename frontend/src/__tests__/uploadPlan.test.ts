import { describe, it, expect } from "vitest";
import { sortFilesNatural, isArchiveName, planBatches, naturalCompare } from "../utils/uploadPlan";

const f = (name: string, size = 10) => new File([new Uint8Array(size)], name);

describe("uploadPlan", () => {
  it("ordena de forma natural sin depender de nombres numéricos", () => {
    const names = sortFilesNatural([f("10.png"), f("2.png"), f("hola.webp"), f("1.webp")]).map((x) => x.name);
    expect(names).toEqual(["1.webp", "2.png", "10.png", "hola.webp"]);
    expect(naturalCompare("a2", "a10")).toBeLessThan(0);
  });

  it("reconoce ZIP/CBZ por extensión", () => {
    expect(isArchiveName("cap.ZIP")).toBe(true);
    expect(isArchiveName("cap.cbz")).toBe(true);
    expect(isArchiveName("1.webp")).toBe(false);
  });

  it("agrupa en lotes sin perder ni duplicar archivos", () => {
    const files = Array.from({ length: 60 }, (_, i) => f(`${i}.png`));
    const batches = planBatches(files);
    expect(batches.length).toBeGreaterThan(1);
    expect(batches.flat()).toHaveLength(60);
  });
});
