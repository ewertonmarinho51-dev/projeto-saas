import { expect, test } from "@playwright/test";

import { TELAS, coletar, entrar, estado, incluirItem, itens, novaPesquisa, preencherItem } from "./apoio";

/** Rede ruim em ambiente controlado: caída, lenta e servidor respondendo erro. */
const SEM_RESPOSTA = /O servidor não respondeu/;

test("rede cai ao enviar: a tela e o texto ficam, e reenviar funciona (QA-02)", async ({ page, context }) => {
  await entrar(page, "jornada_4");
  await page.goto("/app/precos/nova");
  await page.getByLabel("Nome da pesquisa").fill("Rede caiu (fictícia)");
  await page.getByLabel("Objeto").fill("Texto que não pode sumir");
  await context.setOffline(true);
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await expect(page.getByText(SEM_RESPOSTA)).toBeVisible();
  await expect(page.getByLabel("Objeto")).toHaveValue("Texto que não pode sumir");
  await page.screenshot({ path: `${TELAS}/rede-caiu-nova-pesquisa.png`, fullPage: true });
  await context.setOffline(false);
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await page.waitForURL(/\?criada=1$/);

  // Item à mão e ato de um clique.
  const form = await preencherItem(page, "Caneta fictícia", "UN", "5");
  await context.setOffline(true);
  await form.getByRole("button", { name: "Incluir item" }).click();
  await expect(form.getByText(SEM_RESPOSTA)).toBeVisible();
  await expect(form.getByLabel("Descrição")).toHaveValue("Caneta fictícia");
  await page.getByRole("button", { name: "Duplicar" }).click();
  await expect(page.getByTestId("acoes-da-pesquisa").getByText(SEM_RESPOSTA)).toBeVisible();
  await context.setOffline(false);
  await form.getByRole("button", { name: "Incluir item" }).click();
  await expect(itens(page)).toHaveCount(1);

  // Coleta: sem rede, a pesquisa continua na tela e o botão volta.
  const coletarPrecos = page.getByRole("button", { name: "Coletar preços" });
  await context.setOffline(true);
  await coletarPrecos.click();
  await expect(page.getByText(SEM_RESPOSTA).last()).toBeVisible();
  await expect(coletarPrecos).toBeEnabled();
  await expect(itens(page)).toHaveCount(1);
  await context.setOffline(false);
});

test("resposta perdida depois de gravar: repetir não duplica o item (QA-12)", async ({ page }) => {
  await entrar(page, "jornada_5");
  await novaPesquisa(page, "Resposta perdida (fictícia)");
  const form = await preencherItem(page, "Caneta fictícia", "UN", "5");
  // O servidor grava; só a resposta não chega.
  await page.route("**/app/precos/**", async (rota) => {
    if (rota.request().method() !== "POST") return rota.continue();
    await rota.fetch();
    await rota.abort("connectionreset");
  }, { times: 1 });
  await form.getByRole("button", { name: "Incluir item" }).click();
  await expect(form.getByText(SEM_RESPOSTA)).toBeVisible();
  await expect(form.getByText(/repetir não cria outro igual/)).toBeVisible();
  // Repetir manda a MESMA chave de idempotência: a API devolve o item gravado.
  await form.getByRole("button", { name: "Incluir item" }).click();
  await expect(form.getByText(/Item incluído/)).toBeVisible();
  await page.reload();
  await expect(itens(page)).toHaveCount(1);
});

test("rede cai no login: a página continua de pé (QA-02)", async ({ page, context }) => {
  const conta = estado.contas.jornada_4;
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(conta.email);
  await page.getByLabel("Senha", { exact: true }).fill(conta.senha);
  await context.setOffline(true);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await expect(page.getByText(SEM_RESPOSTA)).toBeVisible();
  await expect(page.getByLabel("E-mail institucional")).toHaveValue(conta.email);
  await context.setOffline(false);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);
});

test("sessão encerrada no meio do formulário não destrói o texto (QA-02)", async ({ page, context }) => {
  await entrar(page, "jornada_4");
  await page.goto("/app/precos/nova");
  await page.getByLabel("Nome da pesquisa").fill("Sessão terminou (fictícia)");
  await context.clearCookies();
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await expect(page.getByText(/sua sessão (expirou|pode ter terminado)/i)).toBeVisible();
  await expect(page.getByLabel("Nome da pesquisa")).toHaveValue("Sessão terminou (fictícia)");
});

test("rede cai ao mexer na cesta: a marcação destrava e a próxima grava (QA-04)", async ({ page, context }) => {
  test.setTimeout(150_000);
  await entrar(page, "jornada_5");
  await novaPesquisa(page, "Cesta sem rede (fictícia)");
  await incluirItem(page, "GASOLINA COMUM", "LITRO", "100");
  await coletar(page);
  await itens(page).first().getByRole("link").click();
  const primeira = page.getByTestId("referencia").first();
  const controle = primeira.getByTestId("controle-cesta");
  await expect(primeira).toHaveAttribute("data-na-cesta", "1");

  await context.setOffline(true);
  await primeira.getByRole("button", { name: "Retirar da cesta" }).click();
  await expect(page.getByTestId("aviso-cesta")).toContainText("não foi confirmada");
  await expect(controle).not.toHaveAttribute("aria-busy", "true");
  await expect(primeira).toHaveAttribute("data-na-cesta", "1");
  await page.screenshot({ path: `${TELAS}/rede-caiu-cesta.png` });

  // Concluir sem rede: motivo ao lado do botão, justificativa preservada.
  const concluir = page.getByTestId("concluir-e-avancar");
  await concluir.getByLabel("Justificativa").fill("Justificativa fictícia");
  await concluir.getByRole("button", { name: "Concluir item e avançar" }).click();
  await expect(concluir.getByTestId("erro-concluir")).toContainText("não respondeu");
  await expect(concluir.getByLabel("Justificativa")).toHaveValue("Justificativa fictícia");

  await context.setOffline(false);
  await primeira.getByRole("button", { name: "Retirar da cesta" }).click();
  await expect(primeira).toHaveAttribute("data-na-cesta", "0");
  await page.reload();
  await expect(page.locator("[data-testid=referencia][data-na-cesta='0']")).toHaveCount(1);
});

test("rede lenta: o botão mostra que está trabalhando e o segundo clique não duplica", async ({ page }) => {
  await entrar(page, "jornada_5");
  await page.goto("/app/precos/nova");
  let envios = 0;
  await page.route("**/app/precos/nova", async (rota) => {
    if (rota.request().method() !== "POST") return rota.continue();
    envios += 1;
    await new Promise((r) => setTimeout(r, 1500));
    await rota.continue();
  });
  await page.getByLabel("Nome da pesquisa").fill("Rede lenta (fictícia)");
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  const enviando = page.getByRole("button", { name: "Criando" });
  await expect(enviando).toBeDisabled();
  await page.getByLabel("Nome da pesquisa").press("Enter"); // segundo envio pelo teclado
  await page.waitForURL(/\?criada=1$/);
  expect(envios).toBe(1);
});

test("acompanhamento do lote sobrevive a erro 503 e retoma sozinho", async ({ page }) => {
  test.setTimeout(120_000);
  await entrar(page, "jornada_5");
  await novaPesquisa(page, "Acompanhamento instável (fictícia)");
  await incluirItem(page, "GASOLINA COMUM", "LITRO", "10");
  let falhas = 0;
  await page.route("**/app/precos/jobs/*", (rota) =>
    falhas++ < 2 ? rota.fulfill({ status: 503, body: "{}" }) : rota.continue(),
  );
  await page.getByRole("button", { name: "Coletar preços" }).click();
  await expect(page.getByText("Sem resposta do servidor; tentando de novo.")).toBeVisible();
  await expect(page.getByTestId("progresso-coleta")).toHaveAttribute("data-job", "succeeded", { timeout: 90_000 });
});
