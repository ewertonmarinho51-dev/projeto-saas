import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { hojeEmBrasilia } from "@/components/data";
import { RegistroDeCotacao } from "@/components/registro-cotacao";
import { Alert, Button, PageHead } from "@/design-system";
import { chamarApi, ErroDaApi, precosHabilitado, type ConvitesDaPesquisa, type PesquisaDePrecos } from "@/lib/api";

export const metadata: Metadata = { title: "Registrar cotação" };

const UUID = /^[0-9a-f-]{36}$/i;
const FECHADAS = new Set(["completed", "applied", "archived"]);

export default async function Registrar({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!precosHabilitado() || !UUID.test(id)) notFound();
  const [p, lista] = await Promise.all([
    chamarApi<PesquisaDePrecos>(`/precos/pesquisas/${id}`).then((r) => r.dados),
    chamarApi<ConvitesDaPesquisa>(`/precos/pesquisas/${id}/convites`).then((r) => r.dados),
  ]).catch((e: unknown) => {
    if (e instanceof ErroDaApi && e.status === 404) notFound();
    throw e;
  });
  if (!lista.ligada) notFound();
  return (
    <>
      <PageHead
        title="Registrar cotação recebida"
        desc="Para proposta que chegou por e-mail, ofício ou protocolo. Ela entra pendente de análise, como as do portal."
        actions={
          <Button variant="ghost" icon="arrow-left" href={`/app/precos/${id}/fornecedores`}>
            Voltar aos fornecedores
          </Button>
        }
      />
      {!p.pode_alterar || FECHADAS.has(p.estado) ? (
        <Alert variant="neutral" title={p.pode_alterar ? "Esta pesquisa está concluída." : "Só quem criou a pesquisa, ou o administrador, registra cotação."} />
      ) : p.itens.length === 0 ? (
        <Alert variant="neutral" title="Esta pesquisa ainda não tem itens." />
      ) : (
        <RegistroDeCotacao
          pesquisa={id}
          hoje={hojeEmBrasilia()}
          itens={p.itens.map((i) => ({
            id: i.id,
            numero: i.numero,
            descricao: i.descricao,
            unidade: i.unidade ?? "",
            quantidade: i.quantidade?.valor ?? null,
          }))}
        />
      )}
    </>
  );
}
