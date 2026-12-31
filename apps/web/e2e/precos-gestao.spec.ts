import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

/**
 * Gestão da cotação (M10a) contra a pilha real: incluir item à mão,
 * editar, retirar, duplicar a pesquisa e arquivar a cópia. Conta própria:
 * o limite da API é por usuário.
 */
const estado = JSON.parse(readFileSync(process.env.GOVCONECT_E2E_ESTADO ?? "", "utf8")) as {
  contas: Record<string, { email: string; senha: string }>;
};

test("incluir, editar, pesquisar e retirar item; duplicar, revisar e arquivar", async ({ page }) => {
  await page.goto("/entrar");
  await page.getByLabel("E-mail institucional").fill(estado.contas.a1_gestao.email);
  await page.getByLabel("Senha", { exact: true }).fill(estado.contas.a1_gestao.senha);
  await page.getByRole("button", { name: "Entrar", exact: true }).click();
  await page.waitForURL(/\/app$/);

  await page.goto("/app/precos/nova");
  const nome = `Gestão E2E ${Date.now()}`;
  await page.getByLabel("Nome da pesquisa").fill(nome);
  await page.getByRole("button", { name: "Criar pesquisa" }).click();
  await expect(page).toHaveURL(/\/app\/precos\/[0-9a-f-]{36}\?criada=1$/);
  const pesquisa = page.url().split("/app/precos/")[1].split("?")[0];

  // Data-base e responsável corrigidos depois de criar; sobrevivem à recarga.
  await page.getByRole("button", { name: "Editar dados" }).click();
  await page.getByRole("dialog").getByLabel("Data-base").fill("2026-01-15");
  await page.getByRole("dialog").getByLabel("Responsável").fill("Servidora E2E");
  await page.getByRole("button", { name: "Salvar dados" }).click();
  await expect(page.getByText("Dados salvos.")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("indicadores-da-pesquisa")).toContainText("15/01/2026");
  await expect(page.getByTestId("indicadores-da-pesquisa")).toContainText("Servidora E2E");

  // Incluir à mão.
  await page.getByTestId("incluir-item").locator("summary").click();
  const novo = page.getByTestId("novo-item");
  await novo.getByLabel("Descrição").fill("Caneta esferográfica azul, ponta média (E2E)");
  await novo.getByLabel("Unidade").fill("UN");
  await novo.getByLabel("Quantidade").fill("10");
  await novo.getByRole("button", { name: "Incluir item" }).click();
  await expect(page.getByText("Item incluído.")).toBeVisible();
  const linhas = page.locator("section[aria-labelledby=titulo-itens] tbody tr");
  await expect(linhas).toHaveCount(1);
  // Com item aberto, concluir a cotação fica travado e diz por quê.
  await expect(page.getByRole("button", { name: "Concluir cotação" })).toBeDisabled();
  await expect(page.getByText("Faltam 1.")).toBeVisible();

  // Editar a quantidade.
  await linhas.first().getByRole("link").click();
  const edicao = page.getByTestId("edicao-item");
  await expect(edicao).toBeVisible();
  await edicao.getByLabel("Quantidade").fill("12");
  await edicao.getByRole("button", { name: "Salvar item" }).click();
  await expect(page.getByText("Item salvo.")).toBeVisible();

  // A busca do item fica no topo, acima da triagem (como no Banco de Preços).
  const caixaDaBusca = await page.getByTestId("busca-item").boundingBox();
  const caixaDaTriagem = await page.getByRole("heading", { name: "Triagem das referências" }).boundingBox();
  expect(caixaDaBusca && caixaDaTriagem && caixaDaBusca.y < caixaDaTriagem.y).toBe(true);

  // Pesquisar preços só deste item, com outro termo: vai pelo worker, a
  // página acompanha e o campo continua com o termo usado.
  await page.getByTestId("busca-item").getByLabel("Termo da busca").fill("Termo diferente E2E");
  await page.getByTestId("busca-item").getByRole("button", { name: "Pesquisar preços" }).click();
  await expect(page).toHaveURL(/\?busca=[0-9a-f-]{36}&termo=Termo%20diferente%20E2E$/);
  await expect(page.getByTestId("busca-item").getByLabel("Termo da busca")).toHaveValue("Termo diferente E2E");
  await expect(page.getByText("Busca concluída")).toBeVisible({ timeout: 30_000 });

  // Retirar (sem motivo: a auditoria é automática).
  await page.getByRole("button", { name: "Retirar item" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Retirar", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/app/precos/${pesquisa}\\?item_retirado=1$`));
  await expect(page.getByText("Item retirado da pesquisa.")).toBeVisible();
  await expect(page.locator("section[aria-labelledby=titulo-itens] tbody tr")).toHaveCount(0);

  // Duplicar e arquivar a cópia.
  await page.getByRole("button", { name: "Duplicar" }).click();
  await expect(page).toHaveURL(/\?duplicada=1$/);
  await expect(page.getByTestId("titulo-pesquisa")).toHaveText(`${nome} (cópia)`);
  // Nova revisão só da cotação concluída (pacote 14/11/2026, UX-02); a
  // criação da revisão é provada em cotacao-automatica.spec.ts.
  await expect(page.getByRole("button", { name: "Nova revisão" })).toHaveCount(0);
  // relatórios só com a cotação concluída (UX-08)
  await expect(page.getByTestId("secao-emissao")).toHaveCount(0);
  await page.getByRole("button", { name: "Arquivar" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Arquivar", exact: true }).click();
  await expect(page).toHaveURL(/\?arquivada=1$/);
  await expect(page.getByText("Pesquisa arquivada.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Arquivar" })).toHaveCount(0);
  await page.screenshot({ path: "e2e/resultados/telas/precos-gestao-1440.png", fullPage: true });
});
