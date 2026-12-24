import { expect, test } from "@playwright/test";

import { TELAS, entrar, incluirItem, itens, novaPesquisa, planilha, preencherItem } from "./apoio";

/**
 * Nada do que a pessoa digitou pode sumir porque o servidor recusou um campo
 * (QA-01), a rede caiu (QA-02) ou ela clicou em outro lugar (QA-03).
 */
test("recusa do servidor não apaga a nova pesquisa (QA-01)", async ({ page }) => {
  await entrar(page, "jornada_2");
  await page.goto("/app/precos/nova");
  await page.getByLabel("Nome da pesquisa").fill("Pesquisa fictícia");
  await page.getByLabel("Objeto").fill("Objeto que levou tempo para escrever");
  await page.getByLabel("Responsável").fill("Servidora Fictícia");
  await page.getByLabel("Para qual órgão é o relatório?").selectOption("outro");
  await page.getByLabel("Nome do outro órgão").fill("   "); // passa no navegador, o servidor recusa
  await page.getByRole("button", { name: "Criar pesquisa" }).click();

  await expect(page.getByText("Informe o nome do outro órgão.")).toBeVisible();
  await expect(page.getByLabel("Nome da pesquisa")).toHaveValue("Pesquisa fictícia");
  await expect(page.getByLabel("Objeto")).toHaveValue("Objeto que levou tempo para escrever");
  await expect(page.getByLabel("Responsável")).toHaveValue("Servidora Fictícia");
  await page.screenshot({ path: `${TELAS}/nova-pesquisa-recusada.png`, fullPage: true });

  // Corrigir só o campo errado basta.
  await page.getByLabel("Nome do outro órgão").fill("Prefeitura Fictícia");
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await page.waitForURL(/\?criada=1$/);
});

test("item à mão: recusado mantém os campos; incluído limpa para o próximo (QA-01)", async ({ page }) => {
  await entrar(page, "jornada_2");
  await novaPesquisa(page, "Itens à mão (fictícia)");
  // Sem item não há o que coletar nem o que dizer sobre preço (QA-10).
  await expect(page.getByRole("button", { name: "Coletar preços" })).toHaveCount(0);
  await expect(page.getByText("nenhum item incluído")).toBeVisible();
  for (const quantidade of ["abc", "0", "-5"]) {
    const form = await preencherItem(page, "Caneta azul, ponta média", "UN", quantidade);
    await form.getByRole("button", { name: "Incluir item" }).click();
    await expect(form.getByText(/quantidade precisa ser um número maior que zero/)).toBeVisible();
    await expect(form.getByLabel("Descrição")).toHaveValue("Caneta azul, ponta média");
    await expect(form.getByLabel("Quantidade")).toHaveValue(quantidade);
  }
  await expect(itens(page)).toHaveCount(0);

  await incluirItem(page, "Caneta azul, ponta média", "UN", "12,5");
  const form = page.getByTestId("novo-item");
  await expect(form.getByLabel("Descrição")).toHaveValue("");
  await expect(form.getByLabel("Quantidade")).toHaveValue("");

  // Duplo clique inclui um só.
  const segundo = await preencherItem(page, "Lápis preto", "UN", "3");
  await segundo.getByRole("button", { name: "Incluir item" }).dblclick();
  await expect(itens(page)).toHaveCount(2);
  await page.reload();
  await expect(itens(page)).toHaveCount(2);
});

test("processo recusado mantém nome e objeto (QA-01)", async ({ page }) => {
  await entrar(page, "jornada_2");
  await page.goto("/app/processos");
  await page.getByLabel("Nome do processo").fill("Processo fictício");
  await page.getByLabel("Órgão ou secretaria").fill("   ");
  await page.getByLabel("Objeto da contratação").fill("Objeto escrito com cuidado");
  await page.getByRole("button", { name: "Criar processo" }).click();
  await expect(page.getByText("órgão e objeto são obrigatórios")).toBeVisible();
  await expect(page.getByLabel("Nome do processo")).toHaveValue("Processo fictício");
  await expect(page.getByLabel("Objeto da contratação")).toHaveValue("Objeto escrito com cuidado");
});

test("Formulário Matriz: avisa antes de descartar e reconhece o que já salvou (QA-03)", async ({ page }) => {
  await entrar(page, "jornada_3");
  await page.goto("/app/processos");
  await page.getByLabel("Órgão ou secretaria").fill("Secretaria Fictícia");
  await page.getByLabel("Objeto da contratação").fill("Papel A4 fictício");
  await page.getByRole("button", { name: "Criar processo" }).click();
  await page.waitForURL(/\?criado=1$/);
  const formulario = `${new URL(page.url()).pathname}/formulario`;
  await page.goto(formulario);

  const campo = page.locator("#campo-justificativa");
  const aviso = page.getByTestId("nao-salvo");
  const processos = page.getByRole("navigation", { name: "Navegação principal" }).getByRole("link", { name: "Processos", exact: true });
  await expect(aviso).toHaveCount(0);
  await campo.fill("Vinte minutos de digitação");
  await expect(aviso).toBeVisible();

  // Recusar a saída mantém a tela e o texto.
  const perguntas: string[] = [];
  page.once("dialog", (d) => (perguntas.push(d.message()), d.dismiss()));
  await processos.click();
  await expect.poll(() => perguntas.length).toBe(1);
  expect(perguntas[0]).toContain("ainda não foram salvas");
  await expect(page).toHaveURL(new RegExp(`${formulario}$`));
  await expect(campo).toHaveValue("Vinte minutos de digitação");

  // Recarregar também pergunta (diálogo do próprio navegador).
  const recarga = page.waitForEvent("dialog");
  const pedido = page.evaluate(() => location.reload()).catch(() => {});
  const nativo = await recarga;
  expect(nativo.type()).toBe("beforeunload");
  await nativo.dismiss();
  await pedido;
  await expect(campo).toHaveValue("Vinte minutos de digitação");

  // Salvo: o aviso some e sair não pergunta mais.
  await page.getByRole("button", { name: "Salvar rascunho" }).click();
  await page.waitForURL(/\?salvo=1$/);
  await expect(aviso).toHaveCount(0);
  let inesperado = false;
  page.on("dialog", (d) => ((inesperado = true), d.accept()));
  await processos.click();
  await expect(page).toHaveURL(/\/app\/processos$/);
  expect(inesperado).toBe(false);
  await page.goto(formulario);
  await expect(campo).toHaveValue("Vinte minutos de digitação");
});

test("planilha: arquivo que não é XLSX e linha inválida são recusados sem gravar", async ({ page }) => {
  await entrar(page, "jornada_2");
  await novaPesquisa(page, "Planilha inválida (fictícia)");
  const campo = page.getByLabel("Planilha de itens (XLSX)");
  await campo.setInputFiles({ name: "falsa.xlsx", mimeType: "application/octet-stream", buffer: Buffer.from("não é planilha") });
  await page.getByRole("button", { name: "Conferir planilha" }).click();
  await expect(page.getByText("O arquivo não é uma planilha XLSX legível.")).toBeVisible();

  await campo.setInputFiles(
    planilha([
      ["Descrição", "Unidade", "Quantidade"],
      ["Caneta fictícia", "UN", "muitas"],
    ]),
  );
  await page.getByRole("button", { name: "Conferir planilha" }).click();
  await expect(page.getByTestId("plano-importacao")).toContainText("Nada será gravado até corrigir");
  await expect(page.getByRole("button", { name: "Confirmar importação" })).toHaveCount(0);
  await page.reload();
  await expect(itens(page)).toHaveCount(0);
});

test("link de recuperação vencido explica o que houve (QA-07)", async ({ page }) => {
  await page.goto("/auth/confirmar?token_hash=ficticio&type=recovery");
  await expect(page).toHaveURL(/\/entrar\/recuperar\?expirado=1$/);
  await expect(page.getByText("Este link expirou ou já foi usado.")).toBeVisible();
  await page.goto("/entrar/recuperar");
  await expect(page.getByText("Este link expirou ou já foi usado.")).toHaveCount(0);
});
