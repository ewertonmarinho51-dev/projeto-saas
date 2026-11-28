import { readFileSync } from "node:fs";

import { expect, test, type Browser, type Page } from "@playwright/test";

/**
 * A cotação continua com o navegador fechado e a sessão do navegador
 * encerrada (ADR-012, 28/11/2026). Pilha real: GoTrue, PostgREST, Redis e
 * worker Celery de verdade; a API abre a sessão própria do lote com a chave
 * descartável da pilha.
 *
 * Em produção (27/11/2026) o lote morria quando o token de 1 h do usuário
 * vencia, e só a tela aberta o retomava. Aqui o servidor:
 *   1. cria a cotação, importa a planilha e a cotação automática começa;
 *   2. SAI (encerra a sessão do navegador no Auth) e fecha o navegador;
 *   3. volta num navegador novo, sem `?job=` na URL, e encontra o lote
 *      concluído, com o resumo, as propostas e o relatório emitido.
 * A expiração de verdade do token (1 h) é provada no relógio controlado
 * (`test_sessao_lote.py`) e a renovação no GoTrue real (`test_rls_sessao_lote.py`).
 */
const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, { email: string; senha: string }>;
  planilha_cotacao: string;
};
const conta = estado.contas.cotador_sessao;

async function entrar(page: Page) {
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(conta.email);
  await page.getByLabel("Senha", { exact: true }).fill(conta.senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);
}

async function navegadorNovo(browser: Browser) {
  const contexto = await browser.newContext();
  return { contexto, page: await contexto.newPage() };
}

test("lote continua com o navegador fechado e a sessão encerrada", async ({ browser }) => {
  test.setTimeout(240_000);

  // 1. Primeiro navegador: cria, importa, a automática começa.
  const primeiro = await navegadorNovo(browser);
  let page = primeiro.page;
  await entrar(page);
  await page.goto("/app/precos");
  await page.getByRole("link", { name: "Nova pesquisa" }).click();
  await page.getByLabel("Nome da pesquisa").fill("Cotação com o navegador fechado (E2E)");
  await page.getByLabel("Objeto").fill("Prova de continuidade do lote.");
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await expect(page).toHaveURL(/\/app\/precos\/[0-9a-f-]{36}\?criada=1$/);
  const pesquisa = page.url().split("/app/precos/")[1].split("?")[0];
  await page.getByLabel("Planilha de itens (XLSX)").setInputFiles(estado.planilha_cotacao);
  await page.getByRole("button", { name: "Conferir planilha" }).click();
  await page.getByRole("button", { name: "Confirmar importação" }).click();
  await expect(page).toHaveURL(/\?importada=1&job=[0-9a-f-]{36}$/);
  const job = new URL(page.url()).searchParams.get("job");
  expect(job).toBeTruthy();

  await page.screenshot({ path: "e2e/resultados/telas/cotacao-sem-navegador-1-inicio-1440.png", fullPage: true });

  // 2. Sair (encerra a sessão DESTE navegador no Auth) e fechar o navegador.
  await page.getByRole("button", { name: "Sair", exact: true }).click();
  await page.waitForURL(/\/entrar\?saiu=1/);
  await primeiro.contexto.close();

  // 3. Navegador novo, sem `?job=`: o lote terminou sozinho no servidor.
  const segundo = await navegadorNovo(browser);
  page = segundo.page;
  await entrar(page);
  await page.goto(`/app/precos/${pesquisa}`);
  // a página acha o lote pela cotação (`coleta/atual`) e o painel se
  // atualiza sozinho até o fim — sem recarregar e sem `?job=`
  const progresso = page.getByTestId("progresso-coleta");
  await expect(progresso).toHaveAttribute("data-job", "succeeded", { timeout: 120_000 });
  await expect(page.getByTestId("resumo-do-lote")).toContainText(/Pronto para revisão\s*2/);
  await page.screenshot({ path: "e2e/resultados/telas/cotacao-sem-navegador-2-volta-1440.png", fullPage: true });

  // 4. Relatório: conclui as aptas e emite o PDF, com a sessão nova.
  await page.getByTestId("fechamento-pesquisa").getByRole("button", { name: "Concluir cotação" }).click();
  await expect(page).toHaveURL(/\?concluida=1$/, { timeout: 30_000 });
  await page.reload();
  const secao = page.getByTestId("secao-emissao");
  await secao.getByRole("button", { name: "Relatório de Cotação (PDF)" }).click();
  const aviso = page.getByRole("dialog", { name: "Preços que merecem conferência" });
  if (await aviso.isVisible().catch(() => false)) {
    await aviso.getByRole("button", { name: "Estou ciente, gerar relatório" }).click();
  }
  const pronto = page.getByTestId("progresso-relatorio");
  await expect(pronto).toContainText("Relatório pronto", { timeout: 120_000 });
  const [arquivo] = await Promise.all([
    page.waitForEvent("download"),
    pronto.getByRole("link", { name: /^Baixar / }).click(),
  ]);
  expect(arquivo.suggestedFilename()).toMatch(/\.pdf$/);
  await segundo.contexto.close();
});
