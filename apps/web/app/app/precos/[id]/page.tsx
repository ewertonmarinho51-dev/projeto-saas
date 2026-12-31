import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { ColetaDaPesquisa } from "@/components/coleta";
import { PainelDeEmissao, ProgressoDoRelatorio } from "@/components/emissao";
import { AplicarAoProcesso } from "@/components/aplicar-processo";
import { RelatoriosEmitidos } from "@/components/relatorios-emitidos";
import { DestinatarioDaPesquisa } from "@/components/destinatario";
import { etapasDaPesquisa, SECAO } from "@/components/etapas-da-pesquisa";
import { EditarDados, FechamentoDaPesquisa, GestaoDaPesquisa, NovaRevisao, NovoItem } from "@/components/gestao-cotacao";
import { AreaRecolhivel } from "@/components/area-recolhivel";
import { ImportarPlanilha } from "@/components/importar-planilha";
import {
  dataCurta,
  ordenarPorAtencao,
  RETOMAVEIS,
  rotuloDaPendencia,
  rotuloSituacaoDoItem,
  situacaoDoItemNaTela,
  rotuloEstadoPesquisa,
  rotuloMetodo,
} from "@/components/precos";
import { situacaoDaPesquisa } from "@/components/situacao";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  KpiCard,
  PageHead,
  StatusBadge,
  Stepper,
  TableContainer,
} from "@/design-system";
import {
  chamarApi,
  ErroDaApi,
  precosHabilitado,
  type ConvitesDaPesquisa,
  type HistoricoDeEmissoes,
  type Job,
  type OrgaoDoMunicipio,
  type PesquisaDePrecos,
  type PreparoDaEmissao,
  type PreviaDaAplicacao,
} from "@/lib/api";

export const metadata: Metadata = { title: "Pesquisa de preços" };

const UUID = /^[0-9a-f-]{36}$/i;

const IMUTAVEIS = new Set(["applied", "archived"]);
// Coletar e importar só com a cotação ABERTA: a concluída muda por Nova
// revisão (validação em produção, 15/11/2026 — a tela ainda oferecia as duas).
const FECHADAS = new Set(["completed", "applied", "archived"]);
// Relatórios só com a cotação concluída (pacote de 14/11/2026, UX-08; a
// API recusa o resto com 409 QUOTATION_NOT_COMPLETED).
const EMITIVEIS = new Set(["completed", "applied"]);

// Destino de etapa do fluxo: a barra do topo é fixa, e a seção não pode
// parar embaixo dela ao rolar.
const ALVO = "scroll-mt-[calc(var(--topbar-height)+var(--space-4))]";

// Resumo de um lote terminado aparece ao voltar por até 12 h; depois a
// cotação mostra só os itens (que já dizem a pendência de cada um).
const RESUMO_RECENTE_MS = 12 * 60 * 60 * 1000;
const FOLGA_DO_LOTE_MS = 10_000;

type Lote = { id: string; encerrado: boolean };

async function loteParaAcompanhar(pesquisa: string): Promise<Lote | null> {
  try {
    const { dados } = await chamarApi<Job>(`/precos/pesquisas/${pesquisa}/coleta/atual`);
    if (!UUID.test(dados.id)) return null;
    if (dados.estado === "queued" || dados.estado === "running") return { id: dados.id, encerrado: false };
    if (dados.estado === "failed" && RETOMAVEIS.has(dados.erro_codigo)) return { id: dados.id, encerrado: false };
    const fim = Date.parse(dados.concluido_em ?? "");
    const idade = Date.now() - fim;
    if (!Number.isFinite(fim) || idade >= RESUMO_RECENTE_MS) return null;
    // Terminou bem antes desta renderização: os itens lidos acima já são os
    // finais. A folga cobre o lote que acaba entre uma leitura e a outra.
    return { id: dados.id, encerrado: dados.estado === "succeeded" && idade > FOLGA_DO_LOTE_MS };
  } catch {
    return null; // sem lote (404) ou API fora: a página segue sem o painel
  }
}

export default async function Pesquisa({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  if (!precosHabilitado()) notFound();
  const { id } = await params;
  const { job, relatorio, criada, importada, aplicada, duplicada, arquivada, item_retirado, concluida, revisao, item } =
    await searchParams;
  const jobDaUrl = typeof job === "string" && UUID.test(job) ? job : null;
  const relatorioId = typeof relatorio === "string" && UUID.test(relatorio) ? relatorio : null;
  if (!UUID.test(id)) notFound();

  let p: PesquisaDePrecos;
  try {
    p = (await chamarApi<PesquisaDePrecos>(`/precos/pesquisas/${id}`)).dados;
  } catch (e) {
    if (e instanceof ErroDaApi && e.status === 404) notFound();
    throw e;
  }
  // Sem `?job=`, o lote mais recente da cotação: quem saiu e voltou encontra
  // o progresso, o resumo recente ou a retomada da sessão que venceu.
  const lote = jobDaUrl || FECHADAS.has(p.estado) ? null : await loteParaAcompanhar(id);
  const jobId = jobDaUrl ?? lote?.id ?? null;
  // Primeiro o que exige atenção, depois as propostas aptas, por último o concluído.
  const listados = ordenarPorAtencao(p.itens);
  // Aplicar ao processo: a prévia só faz sentido com a pesquisa concluída
  // (ou já aplicada, para dizer isso). Erro na prévia não derruba a página.
  // A emissão também não derruba: sem preparo, a seção diz que não deu.
  const [previa, preparo, orgaos, emitidos, externa] = await Promise.all([
    p.estado === "completed" || p.estado === "applied"
      ? chamarApi<PreviaDaAplicacao>(`/precos/pesquisas/${id}/aplicacao`).then((r) => r.dados).catch(() => null)
      : null,
    EMITIVEIS.has(p.estado) && p.itens.length > 0
      ? chamarApi<PreparoDaEmissao>(`/precos/pesquisas/${id}/emissao`, { tempoMs: 60_000 }).then((r) => r.dados).catch(() => null)
      : null,
    p.itens.length > 0
      ? chamarApi<OrgaoDoMunicipio[]>("/precos/orgaos-destinatarios").then((r) => r.dados).catch(() => [])
      : [],
    // O histórico cobre a cotação inteira: na revisão aberta, ele mostra o
    // que já saiu pelas versões anteriores.
    chamarApi<HistoricoDeEmissoes>(`/precos/pesquisas/${id}/relatorios-emitidos`).then((r) => r.dados).catch(() => null),
    p.itens.length > 0
      ? chamarApi<ConvitesDaPesquisa>(`/precos/pesquisas/${id}/convites`).then((r) => r.dados).catch(() => null)
      : null,
  ]);

  const aviso =
    criada === "1"
      ? "Pesquisa criada. Importe a planilha de itens para começar."
      : importada === "1"
        ? jobId
          ? "Planilha importada. A cotação automática dos itens pendentes começou; acompanhe abaixo."
          : "Planilha importada. Os itens novos estão pendentes de coleta."
        : duplicada === "1"
          ? "Pesquisa duplicada: mesmos itens, nenhum preço. A coleta é refeita na nova data-base."
          : arquivada === "1"
            ? "Pesquisa arquivada. Nada foi apagado."
            : item_retirado === "1"
              ? "Item retirado da pesquisa. Ele continua na trilha."
              : concluida === "1"
                ? "Cotação concluída. Agora ela pode ser aplicada ao processo."
                : revisao === "1"
                  ? "Revisão criada: esta é a versão nova, editável. A anterior ficou guardada."
                  : aplicada === "1"
                    ? "Preços aplicados ao processo. Os documentos descartados precisam ser gerados novamente."
                    : item === "concluido"
                      ? "Item concluído. Não há outro item por concluir nesta pesquisa."
                      : null;
  const concluidos = p.itens.filter((i) => i.estado === "complete").length;
  const faltam = p.itens.length - concluidos;
  // "Concluir cotação" aceita junto as propostas aptas: falta só o resto.
  const aptas = p.itens.filter((i) => i.estado !== "complete" && i.apta).length;
  const comPreco = p.itens.filter((i) => i.preco_estimado).length;
  const semPreco = p.itens.length - comPreco;
  const valorGlobal = p.valor_global ?? p.soma_dos_itens;
  const comErro = p.itens.filter((i) => i.estado === "error" || i.estado === "incomplete").length;

  return (
    <>
      <PageHead
        eyebrow={
          <span className="flex flex-wrap items-center gap-2">
            <Button variant="link" size="sm" icon="arrow-left" href="/app/precos">
              Pesquisas de preços
            </Button>
            <StatusBadge status={situacaoDaPesquisa(p.estado)} label={rotuloEstadoPesquisa(p.estado)} size="sm" />
            <Badge variant="neutral" size="sm">
              Lei nº 14.133/2021, art. 23
            </Badge>
          </span>
        }
        title={<span data-testid="titulo-pesquisa">{p.nome}</span>}
        actions={
          // Ações da pesquisa no cabeçalho (UX-01/UX-02): Nova revisão só
          // da concluída; Duplicar e Arquivar com os mesmos diálogos.
          <div className="flex flex-wrap items-start gap-2" data-testid="acoes-da-pesquisa">
            {EMITIVEIS.has(p.estado) && <NovaRevisao pesquisa={p.id} />}
            {p.pode_alterar && !IMUTAVEIS.has(p.estado) && (
              <EditarDados pesquisa={p.id} dataBase={p.data_base} responsavel={p.responsavel} />
            )}
            <GestaoDaPesquisa pesquisa={p.id} editavel={!IMUTAVEIS.has(p.estado)} />
          </div>
        }
        desc={p.objeto || undefined}
      />

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4" data-testid="indicadores-da-pesquisa">
        <KpiCard
          compact
          label="Valor global"
          icon="currency-circle-dollar"
          dense={(valorGlobal?.exibicao.length ?? 0) > 14}
          value={<span data-testid="valor-global">{valorGlobal?.exibicao ?? "Não calculado"}</span>}
          footnote={`${p.valor_global ? "aplicado ao processo" : "soma dos itens"} · ${comPreco} de ${p.itens.length} com preço`}
        />
        <KpiCard
          compact
          label="Itens concluídos"
          icon="check-circle"
          value={concluidos}
          unit={`de ${p.itens.length}`}
          footnote={faltam === 0 ? "nenhum item em aberto" : "com preço revisado"}
        />
        <KpiCard
          compact
          label="Itens com pendência"
          icon="warning-circle"
          value={faltam}
          delta={comErro > 0 ? (comErro === 1 ? "1 com erro ou incompleto" : `${comErro} com erro ou incompletos`) : undefined}
          deltaTone="warning"
          footnote={
            p.itens.length === 0
              ? "nenhum item incluído"
              : faltam === 0
                ? "todos os itens concluídos"
                : semPreco > 0
                  ? `${semPreco} ainda sem preço`
                  : "em revisão, todos com preço"
          }
        />
        <KpiCard
          compact
          label="Data-base"
          icon="calendar-blank"
          value={dataCurta(p.data_base) || "Não informada"}
          footnote={p.responsavel || "Responsável não informado"}
        />
      </div>

      <Card>
        <Stepper
          ariaLabel="Etapas da pesquisa de preços"
          steps={etapasDaPesquisa(
            p.estado,
            p.itens.length,
            concluidos,
            !IMUTAVEIS.has(p.estado),
            p.itens.some((i) => i.estado !== "pending"),
          )}
        />
      </Card>

      {aviso && <Alert variant="success" title={aviso} />}
      {(jobId || (p.itens.length > 0 && !FECHADAS.has(p.estado))) && (
        // Chave nova a cada renderização: um clique (ou o reenvio do
        // formulário) não põe duas coletas na fila — a API devolve o
        // mesmo job para a mesma chave. O lote acompanhado vem de `?job=`.
        <div id={SECAO.coleta} className={`grid gap-4 ${ALVO}`}>
          <ColetaDaPesquisa
            pesquisa={p.id}
            chave={`web-coleta-${crypto.randomUUID()}`}
            jobId={jobId}
            encerrado={lote?.encerrado}
            aoVoltar={!jobDaUrl}
            editavel={!FECHADAS.has(p.estado)}
            // Só o que o resumo lista: os itens sem referência compatível.
            itens={p.itens
              .filter((i) => i.pendencia === "sem_referencia_compativel")
              .map(({ id, numero, descricao, unidade, pendencia }) => ({ id, numero, descricao, unidade, pendencia }))}
          />
        </div>
      )}

      {!FECHADAS.has(p.estado) && (
        <section id={SECAO.importar} aria-labelledby="titulo-importar" className={`gc-card ${ALVO}`}>
          <div className="gc-card__header gc-card__header--divided">
            <div className="gc-card__titles">
              <h2 id="titulo-importar" className="gc-card__title">
                Importar itens
              </h2>
              <p className="gc-card__subtitle">A planilha do modelo, conferida antes de gravar.</p>
            </div>
          </div>
          <div className="gc-card__body grid gap-3">
            {/* Recolhida depois que há itens (UX-04): a planilha já entrou;
                abrir é para atualizar ou incluir um item à mão. */}
            <AreaRecolhivel
              aberta={p.itens.length === 0}
              testId="area-importacao"
              resumo={p.itens.length === 0 ? "Planilha de itens" : "Importar ou atualizar a planilha"}
            >
                <ImportarPlanilha pesquisa={p.id} />
                <details className="group border-t border-linha pt-3" data-testid="incluir-item">
                  <summary className="cursor-pointer text-[length:var(--gc-fs-sm)] font-[number:var(--weight-medium)] text-acento">
                    Ou inclua um item à mão
                  </summary>
                  <div className="mt-4">
                    <NovoItem pesquisa={p.id} />
                  </div>
                </details>
            </AreaRecolhivel>
          </div>
        </section>
      )}

      <section id={SECAO.itens} aria-labelledby="titulo-itens" className={`gc-card ${ALVO}`}>
        <div className="gc-card__header">
          <div className="gc-card__titles">
            <h2 id="titulo-itens" className="gc-card__title">
              Itens <Badge size="sm">{p.itens.length}</Badge>
            </h2>
            <p className="gc-card__subtitle">
              O que exige atenção vem primeiro; depois as propostas aptas. Abra um item para ver as referências, a
              cesta e a origem de cada preço.
            </p>
          </div>
        </div>
        <div className="gc-card__body gc-card__body--flush">
          {p.itens.length === 0 ? (
            <EmptyState
              icon="tray"
              title="Esta pesquisa ainda não tem itens."
              description="Importe a planilha acima ou inclua um item à mão."
            />
          ) : (
            // Rolagem horizontal no celular: tabela de preço não se espreme em
            // cartões — a comparação entre linhas é o que importa.
            <TableContainer>
              <table className="gc-table" style={{ minWidth: "calc(var(--space-16) * 14)" }}>
                <caption className="gc-sr-only">Itens da pesquisa com preço estimado</caption>
                <thead>
                  <tr>
                    <th scope="col">Nº</th>
                    <th scope="col">Descrição</th>
                    <th scope="col">Unidade</th>
                    <th scope="col" data-align="right">
                      Quantidade
                    </th>
                    <th scope="col">Método</th>
                    <th scope="col" data-align="right">
                      Preço estimado
                    </th>
                    <th scope="col" data-align="right">
                      Total
                    </th>
                    <th scope="col">Situação</th>
                  </tr>
                </thead>
                <tbody>
                  {listados.map((i) => (
                    <tr key={i.id}>
                      <td className="gc-mono text-secundario">{i.numero}</td>
                      <td className="max-w-[calc(var(--space-16)*7)]">
                        <Link
                          prefetch={false}
                          href={`/app/precos/${p.id}/itens/${i.id}`}
                          className="font-[number:var(--weight-medium)] text-texto no-underline hover:underline"
                        >
                          {i.descricao}
                        </Link>
                        {i.codigo && (
                          <span className="gc-table__sub gc-mono">
                            {i.tipo_catalogo ?? "Código"} {i.codigo}
                          </span>
                        )}
                      </td>
                      <td>{i.unidade}</td>
                      <td data-align="right" className="gc-num">
                        {i.quantidade?.exibicao ?? ""}
                      </td>
                      <td>{rotuloMetodo(i.metodo)}</td>
                      <td data-align="right" className="gc-num">
                        {i.preco_estimado?.exibicao ?? ""}
                      </td>
                      <td data-align="right" className="gc-num">
                        {i.preco_total?.exibicao ?? ""}
                      </td>
                      <td>
                        <span className="grid justify-items-start gap-1" data-testid="situacao-item">
                          <StatusBadge status={situacaoDoItemNaTela(i)} label={rotuloSituacaoDoItem(i)} size="sm" />
                          {rotuloDaPendencia(i) && (
                            <span className="text-[length:var(--gc-fs-xs)] text-secundario">{rotuloDaPendencia(i)}</span>
                          )}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableContainer>
          )}
        </div>
      </section>

      {externa?.ligada && (!FECHADAS.has(p.estado) || externa.contadores.todas > 0) && (
        <Card
          title="Cotação com fornecedores"
          subtitle="O fornecedor responde por um endereço próprio, sem conta. Só entra na cesta o preço que você aceitar."
          divided
          className={ALVO}
          actions={
            <Button
              size="sm"
              variant={externa.contadores.pendente > 0 && p.pode_alterar ? "primary" : "secondary"}
              href={`/app/precos/${p.id}/fornecedores${externa.contadores.pendente > 0 ? "?situacao=pendente" : ""}`}
            >
              {externa.contadores.pendente > 0 && p.pode_alterar ? "Analisar respostas" : "Abrir fornecedores"}
            </Button>
          }
        >
          <p data-testid="cotacao-externa">
            {externa.contadores.todas === 0
              ? "Nenhum fornecedor convidado. A lei pede no mínimo três na pesquisa direta."
              : `Cotações: ${externa.contadores.todas}. Pendentes de análise: ${externa.contadores.pendente}. Aceitas: ${externa.contadores.aceita}. Aguardando resposta: ${externa.contadores.aguardando}.`}
          </p>
        </Card>
      )}

      {/* Concluir cotação no RODAPÉ da pesquisa, depois dos itens (UX-02). */}
      <FechamentoDaPesquisa
        pesquisa={p.id}
        estado={p.estado}
        itens={p.itens.length}
        faltam={faltam - aptas}
        aptas={aptas}
      />

      {EMITIVEIS.has(p.estado) && p.itens.length > 0 && (
        <section id={SECAO.relatorios} aria-labelledby="titulo-emissao" className={`gc-card ${ALVO}`} data-testid="secao-emissao">
          <div className="gc-card__header gc-card__header--divided">
            <div className="gc-card__titles">
              <h2 id="titulo-emissao" className="gc-card__title">
                Relatórios
              </h2>
              {preparo && (
                <p className="gc-card__subtitle">
                  Identificador desta versão do resultado:{" "}
                  <span className="gc-mono">{preparo.identificador.slice(0, 16)}</span>. O mesmo resultado gera sempre o
                  mesmo identificador.
                </p>
              )}
            </div>
          </div>
          <div className="gc-card__body grid gap-3">
            <Alert variant="info" title="Cotação concluída">
              <span data-testid="cotacao-concluida">
                Os relatórios abaixo usam esta versão do resultado: Resumido (PDF e DOCX), Memória analítica (XLSX),
                Analítico integral (PDF) e o pacote ZIP.
              </span>
            </Alert>
            <DestinatarioDaPesquisa
              pesquisa={p.id}
              orgaos={orgaos}
              atual={p.destinatario}
              podeAlterar={p.pode_alterar}
            />
            {relatorioId && <ProgressoDoRelatorio jobId={relatorioId} />}
            {preparo ? (
              <PainelDeEmissao pesquisa={p.id} preparo={preparo} chave={`web-rel-${crypto.randomUUID()}`} />
            ) : (
              <Alert variant="neutral" compact>
                Não foi possível preparar a emissão agora. Recarregue a página em instantes.
              </Alert>
            )}
          </div>
        </section>
      )}

      {emitidos === null ? (
        <Alert variant="neutral" compact>
          O histórico de relatórios emitidos não pôde ser lido agora. Recarregue a página em instantes.
        </Alert>
      ) : (
        emitidos.itens.length > 0 && <RelatoriosEmitidos pesquisa={p.id} historico={emitidos} />
      )}

      {(p.estado === "completed" || p.estado === "applied") && (
        <section aria-labelledby="titulo-aplicar" className="gc-card" data-testid="secao-aplicar">
          <div className="gc-card__header gc-card__header--divided">
            <div className="gc-card__titles">
              <h2 id="titulo-aplicar" className="gc-card__title">
                Aplicar ao processo
              </h2>
              <p className="gc-card__subtitle">
                O preço estimado passa a ser o valor da contratação, e é ele que vai para o DFD, o ETP, o TR e o edital.
              </p>
            </div>
          </div>
          <div className="gc-card__body">
            {previa ? (
              <AplicarAoProcesso pesquisa={p.id} previa={previa} />
            ) : (
              <Alert variant="neutral" compact>
                Não foi possível montar a prévia agora. Recarregue a página em instantes.
              </Alert>
            )}
          </div>
        </section>
      )}
    </>
  );
}
