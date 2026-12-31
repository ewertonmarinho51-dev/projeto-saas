import { beforeEach, expect, it, vi } from "vitest";

/** Editar data-base e responsável: o corpo que sai e o que nem sai. */
const api = vi.hoisted(() => ({ chamadas: [] as unknown[][] }));

vi.mock("@/lib/api", () => ({
  ErroDaApi: class extends Error {},
  chamarApi: async (...a: unknown[]) => {
    api.chamadas.push(a);
    return { dados: {} };
  },
}));
vi.mock("next/cache", () => ({ revalidatePath: () => undefined }));
vi.mock("next/navigation", () => ({ redirect: () => undefined }));

const { editarDados } = await import("../app/app/precos/gestao");
const P = "eeeeeeee-0000-4000-8000-000000000001";
const VAZIO = { erro: null, ok: null };

function formulario(campos: Record<string, string>) {
  const f = new FormData();
  for (const [k, v] of Object.entries(campos)) f.set(k, v);
  return f;
}

beforeEach(() => {
  api.chamadas = [];
});

it("manda os dois campos juntos", async () => {
  const r = await editarDados(P, VAZIO, formulario({ data_base: "2026-12-27", responsavel: " Bia " }));
  expect(r.ok).toContain("histórico");
  expect(api.chamadas).toEqual([
    [`/precos/pesquisas/${P}/dados`, { metodo: "PUT", corpo: { data_base: "2026-12-27", responsavel: "Bia" } }],
  ]);
});

it("sem data-base não chama a API", async () => {
  const r = await editarDados(P, VAZIO, formulario({ data_base: "", responsavel: "Bia" }));
  expect(r.erro).toBe("Informe a data-base.");
  expect(api.chamadas).toEqual([]);
});
