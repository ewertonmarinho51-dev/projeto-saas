import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ASSINATURA, ORIGENS, SITUACAO } from "@/components/cotacoes-url";
import { instanteDeBrasilia } from "@/components/data";
import { dataCurta } from "@/components/precos";
import { cnpjFormatado } from "@/components/proposta";
import { AnaliseDaProposta } from "@/components/proposta-recebida";
import { Alert, Badge, Button, Card, DataList, PageHead } from "@/design-system";
import { chamarApi, ErroDaApi, precosHabilitado, type PesquisaDePrecos, type PropostaRecebida } from "@/lib/api";

export const metadata: Metadata = { title: "Cotação do fornecedor" };

const UUID = /^[0-9a-f-]{36}$/i;
const FECHADAS = new Set(["completed", "applied", "archived"]);

export default async function Cotacao({ params }: { params: Promise<{ id: string; conviteId: string }> }) {
  const { id, conviteId } = await params;
  if (!precosHabilitado() || !UUID.test(id) || !UUID.test(conviteId)) notFound();
  const [c, pesquisa] = await Promise.all([
    chamarApi<PropostaRecebida>(`/precos/convites/${conviteId}`).then((r) => r.dados),
    chamarApi<PesquisaDePrecos>(`/precos/pesquisas/${id}`).then((r) => r.dados),
  ]).catch((e: unknown) => {
    if (e instanceof ErroDaApi && e.status === 404) notFound();
    throw e;
  });
  // O convite é de OUTRA pesquisa: o endereço está errado, mesmo que a pessoa leia as duas.
  if (c.pesquisa_id !== id) notFound();
  const altera = c.pode_alterar && !FECHADAS.has(pesquisa.estado);
  const conferida = c.conferencias[0];
  const historico = [
    { quando: c.criado_em, texto: c.origem === "convite" ? "Convite criado" : "Cotação registrada pelo servidor" },
    ...(c.recebida_em && c.origem === "convite" ? [{ quando: c.recebida_em, texto: `Proposta recebida, protocolo ${c.protocolo}` }] : []),
    ...c.conferencias.map((f) => ({
      quando: f.criado_em,
      texto: `Conferência: ${ASSINATURA[f.assinatura].toLowerCase()}${f.por_mim ? ", por você" : ""}${f.observacao ? `. ${f.observacao}` : ""}`,
    })),
    ...c.precos
      .filter((p) => p.decidido_em)
      .map((p) => ({
        quando: p.decidido_em,
        texto: `Item ${p.numero} ${p.decisao === "aceita" ? "aceito" : "recusado"}${p.decidido_por_mim ? ", por você" : ""}`,
      })),
  ].sort((a, b) => b.quando.localeCompare(a.quando));

  return (
    <>
      <PageHead
        title={c.fornecedor}
        desc={`CNPJ ${cnpjFormatado(c.cnpj)}. ${ORIGENS.find((o) => o.value === c.origem)?.label}.`}
        actions={
          <>
            <Button variant="ghost" icon="arrow-left" href={`/app/precos/${id}/fornecedores`}>
              Voltar aos fornecedores
            </Button>
            {c.pode_alterar && c.resposta_id && c.anexo_nome && (
              <Button variant="secondary" icon="file-arrow-down" href={`/app/precos/respostas/${c.resposta_id}/anexo`} reloadDocument>
                Baixar PDF original
              </Button>
            )}
          </>
        }
      />
      <div className="flex flex-wrap gap-2">
        <Badge variant={SITUACAO[c.situacao].cor}>{SITUACAO[c.situacao].rotulo}</Badge>
        {c.resposta_id && <Badge variant={conferida ? "neutral" : "warning"}>Assinatura não verificada pelo sistema</Badge>}
      </div>
      {c.resposta_id && c.pode_alterar && !altera && (
        <Alert variant="neutral" title="A pesquisa está fechada: as decisões não mudam mais." />
      )}
      <Card title={c.resposta_id ? "Proposta" : "Convite"} divided>
        <DataList
          items={[
            { label: "Solicitação", value: c.solicitacao },
            ...(c.resposta_id
              ? [
                  { label: "Quem respondeu", value: [c.respondente, c.cargo].filter(Boolean).join(", ") },
                  { label: "Contato", value: [c.email, c.telefone].filter(Boolean).join(", ") || "Não informado" },
                  { label: "Protocolo", value: <span className="gc-mono">{c.protocolo}</span> },
                  { label: "Recebida em", value: `${instanteDeBrasilia(c.recebida_em)} (Brasília)` },
                  ...(c.data_proposta ? [{ label: "Data da proposta", value: dataCurta(c.data_proposta) }] : []),
                  ...(c.precos[0] ? [{ label: "Válida até", value: dataCurta(c.precos[0].valida_ate) }] : []),
                  ...(c.condicoes ? [{ label: "Condições", value: c.condicoes }] : []),
                  { label: "Itens respondidos", value: `${c.cotados} de ${c.itens}` },
                  { label: "SHA-256 do PDF", value: <span className="gc-mono break-all">{c.anexo_sha256}</span> },
                ]
              : [
                  { label: "Itens pedidos", value: String(c.itens) },
                  { label: "Prazo", value: `${instanteDeBrasilia(c.expira_em)} (Brasília)` },
                  ...(c.motivo_cancelamento ? [{ label: "Motivo do cancelamento", value: c.motivo_cancelamento }] : []),
                ]),
          ]}
        />
      </Card>
      {c.precos.length > 0 && <AnaliseDaProposta proposta={c} podeAlterar={altera} />}
      {c.nao_cotados.length > 0 && (
        <Card title={`Não cotados (${c.nao_cotados.length})`} divided>
          <ul className="grid gap-2">
            {c.nao_cotados.map((i, k) => (
              <li key={k} className="wrap-anywhere">
                <span className="gc-mono text-secundario">{i.numero}</span> {i.descricao}
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Card title="Histórico" divided>
        <ol className="grid gap-3">
          {historico.map((h, k) => (
            <li key={k} className="wrap-anywhere">
              <span className="gc-num text-secundario">{instanteDeBrasilia(h.quando)}</span> {h.texto}
            </li>
          ))}
        </ol>
      </Card>
    </>
  );
}
