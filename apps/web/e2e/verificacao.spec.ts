import { mkdirSync, readFileSync, writeFileSync } from "node:fs";

import { expect, test, type Browser, type Page } from "@playwright/test";

/**
 * Verificação externa do relatório, de ponta a ponta e com documento fictício:
 * o servidor emite no app; o visitante, SEM sessão e em outro contexto do
 * navegador, consulta pelo código, confere o arquivo no próprio aparelho e vê
 * a revogação. API, worker, banco e RLS reais; o Storage da pilha é falso.
 */
const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, { email: string; senha: string }>;
  verificacao: { emitir: string; historico: string; substituido: string; valido: string };
};
const v = estado.verificacao;
const PASTA = "e2e/resultados/verificacao";
mkdirSync(PASTA, { recursive: true });

async function visitante(browser: Browser, largura = 1280): Promise<Page> {
  const contexto = await browser.newContext({
    viewport: { width: largura, height: largura < 500 ? 844 : 900 },
    deviceScaleFactor: 2,
    reducedMotion: "reduce",
  });
  return contexto.newPage();
}

const situacao = (page: Page) => page.getByTestId("situacao");

/** Captura da página e a certeza de que ela não rola para o lado. */
async function capturar(page: Page, nome: string) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), nome).toBeLessThanOrEqual(0);
  await page.screenshot({ path: `${PASTA}/${nome}.png`, fullPage: true });
}

test("emitir, conferir por fora, liberar o arquivo e revogar", async ({ page, browser }) => {
  test.setTimeout(90_000);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(estado.contas.verificador_a.email);
  await page.getByLabel("Senha", { exact: true }).fill(estado.contas.verificador_a.senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);

  await page.goto(`/app/precos/${v.emitir}`);
  await expect(page.getByTestId("secao-emitidos")).toHaveCount(0);
  await page.getByTestId("secao-emissao").getByRole("button", { name: "Relatório de Cotação (PDF)" }).click();
  await page.getByRole("button", { name: "Estou ciente, gerar relatório" }).click();
  const pronto = page.getByTestId("progresso-relatorio");
  await expect(pronto).toContainText("Relatório pronto", { timeout: 90_000 });
  const [baixado] = await Promise.all([
    page.waitForEvent("download"),
    pronto.getByRole("link", { name: /^Baixar / }).click(),
  ]);
  expect(baixado.suggestedFilename()).toMatch(/\.pdf$/);
  const arquivo = await baixado.path();
  writeFileSync(`${PASTA}/relatorio-ficticio.pdf`, readFileSync(arquivo));

  // O histórico aparece sozinho: o registro nasce na entrega.
  const linha = page.getByTestId("relatorio-emitido");
  await expect(linha).toHaveCount(1);
  await expect(linha).toContainText("Válido");
  await expect(linha).toContainText("Download restrito");
  const codigo = (await linha.getByRole("link", { name: /^[0-9A-Z]{4}(-[0-9A-Z]{4}){3}$/ }).textContent())!.trim();

  // Por fora: digitando o código em minúsculas e sem hífen.
  const fora = await visitante(browser);
  await fora.goto("/verificar");
  await capturar(fora, "consulta-1280");
  await fora.getByLabel("Código de verificação").fill(codigo.replaceAll("-", "").toLowerCase());
  await fora.getByRole("button", { name: "Verificar", exact: true }).click();
  await expect(situacao(fora)).toHaveAttribute("data-situacao", "valido");
  await expect(situacao(fora)).toContainText(codigo);
  await expect(fora.getByText("ICP-Brasil").first()).toBeVisible();
  // Nada do conteúdo da pesquisa nem de quem emitiu.
  await expect(fora.locator("main")).not.toContainText("Material de expediente");
  await expect(fora.locator("main")).not.toContainText("verificador_a");
  await expect(fora.locator('meta[name="robots"]')).toHaveAttribute("content", /noindex/);
  await expect(fora.getByRole("link", { name: "Baixar o arquivo original" })).toHaveCount(0);
  const endereco = `/verificar/${codigo}/arquivo`;
  expect((await fora.request.get(endereco)).status()).toBe(404);

  // O arquivo recebido confere, e nenhuma requisição leva o conteúdo.
  const envios: string[] = [];
  fora.on("request", (r) => r.method() !== "GET" && envios.push(r.url()));
  await fora.getByLabel("Arquivo a conferir").setInputFiles(arquivo);
  await expect(fora.getByTestId("conferencia")).toContainText("O arquivo é idêntico ao emitido");
  await capturar(fora, "valido-confere-1280");
  // Um byte a mais já não confere.
  await fora.getByLabel("Arquivo a conferir").setInputFiles({
    name: "adulterado.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.concat([readFileSync(arquivo), Buffer.from("\n")]),
  });
  await expect(fora.getByTestId("conferencia")).toContainText("não corresponde a este código");
  await capturar(fora, "valido-nao-confere-1280");
  expect(envios).toEqual([]);

  // Liberar: a tela avisa do alcance antes.
  await linha.getByRole("button", { name: "Liberar download" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Liberar download" }).click();
  await expect(linha).toContainText("Download público");
  await fora.reload();
  await expect(fora.getByRole("link", { name: "Baixar o arquivo original" })).toBeVisible();
  const publico = await fora.request.get(endereco);
  expect(publico.status()).toBe(200);
  expect(Buffer.compare(await publico.body(), readFileSync(arquivo))).toBe(0);
  await page.screenshot({ path: `${PASTA}/app-emitidos-1280.png`, fullPage: true });

  // Revogar: some o arquivo, fica o registro.
  await linha.getByRole("button", { name: "Revogar" }).click();
  await page.getByLabel("Motivo").fill("Quantitativo do item 1 corrigido");
  await page.screenshot({ path: `${PASTA}/app-revogar-1280.png` });
  await page.getByRole("button", { name: "Revogar relatório" }).click();
  await expect(linha).toContainText("Revogado");
  await expect(linha.getByRole("button")).toHaveCount(0);
  await fora.reload();
  await expect(situacao(fora)).toHaveAttribute("data-situacao", "revogado");
  await expect(fora.locator("main")).not.toContainText("Quantitativo");
  expect((await fora.request.get(endereco)).status()).toBe(404);
  await capturar(fora, "revogado-1280");
});

test("substituído, inexistente e malformado, no computador e no celular", async ({ browser }) => {
  for (const largura of [1280, 390]) {
    const fora = await visitante(browser, largura);
    for (const [nome, codigo, esperado] of [
      ["valido", v.valido, "valido"],
      ["substituido", v.substituido, "substituido"],
      ["inexistente", "0000-0000-0000-0000", "inexistente"],
      ["malformado", "ABC", "inexistente"],
    ]) {
      const erros: string[] = [];
      fora.on("pageerror", (e) => erros.push(e.message));
      await fora.goto(`/verificar/${codigo}`);
      await expect(situacao(fora), nome).toHaveAttribute("data-situacao", esperado);
      await expect(fora.getByRole("heading", { level: 1 })).toHaveCount(1);
      await capturar(fora, `${nome}-${largura}`);
      expect(erros).toEqual([]);
    }
    await fora.goto("/verificar?codigo=");
    await expect(fora.getByRole("alert").filter({ hasText: "Digite o código" })).toBeVisible();
    await capturar(fora, `consulta-vazia-${largura}`);
  }
});
