import { expect, test } from "@playwright/test";

import { TELAS, coletar, entrar, estado, incluirItem, itens, novaPesquisa, planilha, vigiar } from "./apoio";

/**
 * A jornada inteira de um servidor, do login ao arquivamento, incluindo
 * fechar o navegador no meio da coleta e voltar com a mesma sessão.
 */
test.describe.configure({ mode: "serial" });

test("pesquisa de preços: do login ao relatório, com o navegador fechado no meio", async ({ browser }) => {
  test.setTimeout(240_000);
  let contexto = await browser.newContext();
  let page = await contexto.newPage();
  const erros = vigiar(page);
  await entrar(page, "jornada_1");

  // Itens pelos dois caminhos: à mão e pela planilha.
  const id = await novaPesquisa(page, "Jornada completa (fictícia)");
  await incluirItem(page, "GASOLINA COMUM", "LITRO", "1.500,5");
  await expect(itens(page).first()).toContainText("1.500,5");
  // Item incluído e nada coletado: a etapa atual é coletar (QA-05).
  const etapas = page.getByRole("list", { name: "Etapas da pesquisa de preços" });
  await expect(etapas.locator("[aria-current=step]")).toContainText("Coletar preços");

  await page.getByLabel("Planilha de itens (XLSX)").setInputFiles(
    planilha([
      ["Código", "Descrição", "Unidade", "Quantidade"],
      ["", "GASOLINA COMUM", "LITRO", "1500,5"],
      ["", "PAPEL PARA IMPRESSAO A4 75 G RESMA 500 FOLHAS", "RESMA", "40"],
    ]),
  );
  await page.getByRole("button", { name: "Conferir planilha" }).click();
  await expect(page.getByTestId("plano-importacao")).toBeVisible();
  await page.getByRole("button", { name: "Confirmar importação" }).click();
  await page.waitForURL(/importada=1&job=/);

  // Fecha o navegador com o lote em andamento e reabre com a sessão guardada.
  const sessao = await contexto.storageState();
  await contexto.close();
  contexto = await browser.newContext({ storageState: sessao });
  page = await contexto.newPage();
  const errosDepois = vigiar(page);
  await page.goto(`/app/precos/${id}`);
  await expect(page).toHaveURL(new RegExp(id)); // sem novo login
  await expect(page.getByTestId("progresso-coleta")).toHaveAttribute("data-job", "succeeded", { timeout: 90_000 });
  await expect(itens(page)).toHaveCount(2);
  await expect(etapas2(page)).toContainText("Triagem");

  // Escolha de pessoa: retirar e repor persistem depois de recarregar.
  await itens(page).filter({ hasText: "PAPEL" }).getByRole("link").click();
  const referencias = page.getByTestId("referencia");
  await expect(referencias).toHaveCount(4);
  const primeira = referencias.first();
  await primeira.getByRole("button", { name: "Retirar da cesta" }).click();
  await expect(primeira).toHaveAttribute("data-na-cesta", "0");
  await page.reload();
  const fora = page.locator("[data-testid=referencia][data-na-cesta='0']");
  await expect(fora).toHaveCount(1);
  await fora.getByRole("button", { name: "Incluir na cesta" }).click();
  await expect(fora).toHaveCount(0);
  await page.reload();
  await expect(page.locator("[data-testid=referencia][data-na-cesta='1']")).toHaveCount(4);

  // Concluir, gerar e baixar.
  await page.goto(`/app/precos/${id}`);
  await page.getByTestId("fechamento-pesquisa").getByRole("button", { name: "Concluir cotação" }).click();
  await page.waitForURL(/\?concluida=1$/, { timeout: 30_000 });
  await page.getByTestId("secao-emissao").getByRole("button", { name: "Memória analítica (XLSX)" }).click();
  const ciencia = page.getByRole("button", { name: "Estou ciente, gerar relatório" });
  await expect(ciencia.or(page.getByTestId("progresso-relatorio")).first()).toBeVisible();
  if (await ciencia.isVisible()) await ciencia.click();
  const pronto = page.getByTestId("progresso-relatorio");
  await expect(pronto).toContainText("Relatório pronto", { timeout: 120_000 });
  const link = pronto.getByRole("link", { name: /^Baixar / });
  const arquivo = await page.request.get((await link.getAttribute("href"))!);
  expect(arquivo.status()).toBe(200);
  // Pelo cabeçalho, e não pelo nome salvo: esse depende do locale da máquina.
  expect(arquivo.headers()["content-disposition"]).toMatch(/filename\*=UTF-8''[^;]+\.xlsx/);
  expect((await arquivo.body()).subarray(0, 2).toString()).toBe("PK");
  await page.screenshot({ path: `${TELAS}/completa-concluida.png` });
  // A lista mostra o MESMO valor da página, que soma os itens (QA-08).
  const valorDaPagina = (await page.getByText(/^R\$ [\d.]+,\d{2}$/).first().textContent())!.trim();
  await page.goto("/app/precos");
  await expect(page.locator(`a[href="/app/precos/${id}"]`)).not.toContainText("não calculado");
  await expect(page.locator(`a[href="/app/precos/${id}"]`)).toContainText(valorDaPagina);

  expect([...erros, ...errosDepois]).toEqual([]);
  await contexto.close();
});

const etapas2 = (page: import("@playwright/test").Page) =>
  page.getByRole("list", { name: "Etapas da pesquisa de preços" }).locator("[aria-current=step]");

test("duplicar e arquivar: a arquivada sai da lista e continua localizável (QA-06)", async ({ page }) => {
  await entrar(page, "jornada_1");
  const nome = `Para arquivar ${Date.now()}`;
  const id = await novaPesquisa(page, nome);
  await incluirItem(page, "GASOLINA COMUM", "LITRO", "10");
  await page.getByRole("button", { name: "Duplicar" }).click();
  await page.waitForURL(/\?duplicada=1$/);
  expect(page.url()).not.toContain(id);
  await expect(itens(page)).toHaveCount(1);

  await page.goto(`/app/precos/${id}`);
  await page.getByRole("button", { name: "Arquivar" }).click();
  const dialogo = page.getByRole("dialog", { name: "Arquivar a pesquisa" });
  await dialogo.getByRole("button", { name: "Cancelar" }).click(); // cancelar não arquiva
  await expect(page).not.toHaveURL(/arquivada/);
  await page.getByRole("button", { name: "Arquivar" }).click();
  await dialogo.getByRole("button", { name: "Arquivar" }).click();
  await page.waitForURL(/\?arquivada=1$/);

  await page.goto("/app/precos");
  await expect(page.locator(`a[href="/app/precos/${id}"]`)).toHaveCount(0);
  await page.getByRole("link", { name: "Mostrar também as arquivadas" }).click();
  await expect(page.locator(`a[href="/app/precos/${id}"]`)).toContainText("Arquivada");
  await page.screenshot({ path: `${TELAS}/arquivadas.png` });
  await page.getByRole("link", { name: "Ocultar arquivadas" }).click();
  await expect(page.locator(`a[href="/app/precos/${id}"]`)).toHaveCount(0);
});

test("item sem preço no índice: a coleta termina e a tela diz o que falta", async ({ page }) => {
  await entrar(page, "jornada_1");
  await novaPesquisa(page, "Sem referência (fictícia)");
  await incluirItem(page, "Objeto inexistente xyzq fictício", "UN", "1");
  await coletar(page);
  await expect(page.getByTestId("progresso-coleta")).toContainText("Coleta concluída");
  await expect(page.getByRole("button", { name: "Concluir cotação" })).toBeDisabled();
  await expect(page.getByTestId("fechamento-pesquisa")).toContainText("Faltam 1");
});

for (const [tipo, sigla] of [
  ["etp", "ETP"],
  ["tr", "TR"],
  ["edital", "(?:edital|minuta)"],
] as const) {
  test(`sequência documental: com o anterior aprovado, elabora o próximo (${tipo})`, async ({ page }) => {
    test.setTimeout(120_000);
    await entrar(page, "jornada_7");
    await page.goto(`/app/processos/${estado.jornada[tipo]}`);
    const acao = page.getByTestId("proxima-acao");
    await acao.getByRole("button", { name: new RegExp(`Gerar próximo documento: .*${sigla}`, "i") }).click();
    await expect(acao.getByText("Pode sair desta tela")).toBeVisible({ timeout: 15_000 });
    // Sair e voltar não perde nem duplica a elaboração.
    await page.goto("/app/processos");
    await page.goto(`/app/processos/${estado.jornada[tipo]}`);
    await expect(acao.getByText(/pronto para revisão/)).toBeVisible({ timeout: 90_000 });
    await expect(page.getByTestId("documentos-do-processo").getByText("Aguardando revisão")).toHaveCount(1);
  });
}
