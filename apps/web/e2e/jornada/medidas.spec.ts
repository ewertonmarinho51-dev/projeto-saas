import { mkdirSync, writeFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { TELAS, entrar, incluirItem, novaPesquisa, preencherItem, vigiar } from "./apoio";

/**
 * Tempo de abertura, resposta das operações, leituras repetidas e largura das
 * telas da jornada. Os tempos são registrados, não julgados (a pilha local não
 * tem a distância da produção); reprova o que é comportamento: erro de
 * console, 5xx, leitura duplicada e tela que não cabe.
 */
const PASTA = "e2e/resultados/jornada";
const LARGURAS = [360, 768, 1366, 1920];

test("abertura, operações, leituras duplicadas e largura", async ({ page }) => {
  test.setTimeout(180_000);
  const erros = vigiar(page);
  await entrar(page, "jornada_6");
  const pesquisa = `/app/precos/${await novaPesquisa(page, "Medidas (fictícia)")}`;

  const operacoes: Record<string, number> = {};
  const medir = async (nome: string, agir: () => Promise<unknown>) => {
    const inicio = performance.now();
    await agir();
    operacoes[nome] = Math.round(performance.now() - inicio);
  };
  await medir("incluir item", () => incluirItem(page, "GASOLINA COMUM", "LITRO", "10"));
  await medir("coletar 1 item (clique até o resumo)", async () => {
    await page.getByRole("button", { name: "Coletar preços" }).click();
    await expect(page.getByTestId("progresso-coleta")).toHaveAttribute("data-job", "succeeded", { timeout: 90_000 });
  });
  const link = page.locator("section[aria-labelledby=titulo-itens] tbody a").first();
  const item = (await link.getAttribute("href"))!;
  await medir("abrir item pela lista", async () => {
    await link.click();
    await expect(page.getByTestId("referencia").first()).toBeVisible();
  });
  await medir("retirar da cesta (clique até confirmar)", async () => {
    const primeira = page.getByTestId("referencia").first();
    await primeira.getByRole("button", { name: "Retirar da cesta" }).click();
    await expect(primeira).toHaveAttribute("data-na-cesta", "0");
  });

  const paginas = [];
  for (const caminho of ["/app", "/app/processos", "/app/precos", "/app/precos/nova", pesquisa, item, "/app/govbot"]) {
    const leituras: string[] = [];
    const anotar = (r: import("@playwright/test").Request) => {
      if (r.method() === "GET" && !/\/_next\/static\//.test(r.url())) leituras.push(r.url());
    };
    const tempos: number[] = [];
    for (let i = 0; i < 3; i++) {
      leituras.length = 0;
      page.on("request", anotar);
      await page.goto(caminho, { waitUntil: "networkidle" });
      page.off("request", anotar);
      tempos.push(
        await page.evaluate(() => {
          const n = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming;
          return Math.round(n.domContentLoadedEventEnd);
        }),
      );
    }
    const repetidas = leituras.filter((u, i) => leituras.indexOf(u) !== i);
    const estouro: number[] = [];
    for (const largura of LARGURAS) {
      await page.setViewportSize({ width: largura, height: 800 });
      if (await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)) estouro.push(largura);
    }
    await page.setViewportSize({ width: 1366, height: 768 });
    paginas.push({
      pagina: caminho.replace(/[0-9a-f-]{36}/g, ":id"),
      mediana_ms: [...tempos].sort((a, b) => a - b)[1],
      requisicoes: leituras.length,
      repetidas: repetidas.length,
      estouro,
    });
  }

  mkdirSync(PASTA, { recursive: true });
  writeFileSync(`${PASTA}/medidas.json`, JSON.stringify({ paginas, operacoes }, null, 2));
  console.table(paginas);
  console.table(operacoes);
  expect(paginas.filter((p) => p.repetidas || p.estouro.length)).toEqual([]);
  expect(erros).toEqual([]);
});

for (const largura of [360, 768, 1920]) {
  test(`erro de formulário e diálogo cabem em ${largura}px`, async ({ page }) => {
    await page.setViewportSize({ width: largura, height: 800 });
    await entrar(page, "jornada_8");
    await novaPesquisa(page, `Largura ${largura} (fictícia)`);
    const form = await preencherItem(page, "Descrição-comprida-sem-espaço-".repeat(8), "UN", "x");
    await form.getByRole("button", { name: "Incluir item" }).click();
    await expect(form.getByText(/maior que zero/)).toBeVisible();
    await page.screenshot({ path: `${TELAS}/erro-item-${largura}.png`, fullPage: true });
    await page.getByRole("button", { name: "Arquivar" }).click();
    const dialogo = page.getByRole("dialog", { name: "Arquivar a pesquisa" });
    await expect(dialogo.getByRole("button", { name: "Arquivar" })).toBeInViewport({ ratio: 1 });
    await expect(dialogo.getByRole("button", { name: "Cancelar" })).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `${TELAS}/dialogo-${largura}.png` });
  });
}
