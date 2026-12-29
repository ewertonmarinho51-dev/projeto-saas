import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ListaDeFornecedores, NovoConvite } from "@/components/cotacao-externa";
import {
  consultaDasCotacoes,
  enderecoDasCotacoes,
  lerFiltrosDeCotacoes,
  ORDENS,
  ORIGENS,
  SITUACAO,
} from "@/components/cotacoes-url";
import { Button, Card, EmptyState, Field, Input, KpiCard, PageHead, Select } from "@/design-system";
import { chamarApi, ErroDaApi, precosHabilitado, type ConvitesDaPesquisa, type PesquisaDePrecos } from "@/lib/api";

export const metadata: Metadata = { title: "Fornecedores" };

const UUID = /^[0-9a-f-]{36}$/i;
const FECHADAS = new Set(["completed", "applied", "archived"]);

export default async function Fornecedores({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id } = await params;
  if (!precosHabilitado() || !UUID.test(id)) notFound();
  const f = lerFiltrosDeCotacoes(await searchParams);
  const base = `/precos/pesquisas/${id}`;
  const [p, lista] = await Promise.all([
    chamarApi<PesquisaDePrecos>(base).then((r) => r.dados),
    chamarApi<ConvitesDaPesquisa>(`${base}/convites?${consultaDasCotacoes(f)}`).then((r) => r.dados),
  ]).catch((e: unknown) => {
    if (e instanceof ErroDaApi && e.status === 404) notFound();
    throw e;
  });
  if (!lista.ligada) notFound();
  const altera = p.pode_alterar && !FECHADAS.has(p.estado);
  const url = (muda: Parameters<typeof enderecoDasCotacoes>[2]) => enderecoDasCotacoes(id, f, muda);
  const contadores = [["", "Todas", lista.contadores.todas], ...Object.entries(SITUACAO).map(([k, s]) => [k, s.contador, lista.contadores[k]])];
  const filtrada = !!(f.q || f.situacao || f.origem);

  return (
    <>
      <PageHead
        title="Fornecedores"
        desc={`Cotações da pesquisa ${p.nome || p.objeto}. Só entra na cesta o preço que você aceitar.`}
        actions={
          <>
            <Button variant="ghost" icon="arrow-left" href={`/app/precos/${id}`}>
              Voltar à pesquisa
            </Button>
            {altera && (
              <Button variant="secondary" icon="plus" href={`/app/precos/${id}/fornecedores/registrar`}>
                Registrar cotação recebida
              </Button>
            )}
          </>
        }
      />
      <nav aria-label="Situação das cotações" className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        {contadores.map(([k, rotulo, n]) => {
          const ativo = (f.situacao ?? "") === k;
          return (
            <KpiCard
              key={k}
              compact
              label={rotulo}
              value={n ?? 0}
              href={url({ situacao: ativo ? undefined : String(k) || undefined })}
              active={ativo}
            />
          );
        })}
      </nav>
      <form
        key={url({})}
        role="search"
        method="get"
        action={`/app/precos/${id}/fornecedores`}
        className="grid items-end gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_auto]"
      >
        {f.situacao && <input type="hidden" name="situacao" value={f.situacao} />}
        <Field label="Buscar fornecedor" htmlFor="busca">
          <Input id="busca" name="q" type="search" icon="magnifying-glass" defaultValue={f.q ?? ""} maxLength={100} placeholder="Razão social ou CNPJ" />
        </Field>
        <Field label="Origem" htmlFor="origem">
          <Select id="origem" name="origem" defaultValue={f.origem ?? ""} options={[{ value: "", label: "Todas" }, ...ORIGENS]} />
        </Field>
        <Field label="Ordem" htmlFor="ordem">
          <Select id="ordem" name="ordem" defaultValue={f.ordem ?? ORDENS[0].value} options={ORDENS} />
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="secondary">
            Buscar
          </Button>
          {filtrada && (
            <Button variant="ghost" href={`/app/precos/${id}/fornecedores`}>
              Limpar filtros
            </Button>
          )}
        </div>
      </form>
      <Card
        flush
        footer={
          lista.paginas > 1 && (
            <nav aria-label="Páginas" className="flex w-full flex-wrap items-center justify-between gap-3">
              {lista.pagina > 1 ? (
                <Button size="sm" variant="secondary" icon="arrow-left" href={url({ pagina: String(lista.pagina - 1) })}>
                  Anterior
                </Button>
              ) : (
                <span />
              )}
              <span className="gc-num">
                Página {lista.pagina} de {lista.paginas}
              </span>
              {lista.pagina < lista.paginas ? (
                <Button size="sm" variant="secondary" iconRight="arrow-right" href={url({ pagina: String(lista.pagina + 1) })}>
                  Próxima
                </Button>
              ) : (
                <span />
              )}
            </nav>
          )
        }
      >
        {lista.convites.length > 0 ? (
          <ListaDeFornecedores pesquisa={id} convites={lista.convites} podeAlterar={altera} />
        ) : (
          <EmptyState
            icon={filtrada ? "magnifying-glass" : "users-three"}
            title={filtrada ? "Nenhuma cotação com estes filtros." : "Nenhum fornecedor ainda."}
            description={
              filtrada
                ? "A busca olha todas as cotações desta pesquisa."
                : altera
                  ? "Convide pelo portal ou registre uma proposta que já chegou."
                  : undefined
            }
          />
        )}
      </Card>
      {altera && (
        <Card>
          <NovoConvite
            pesquisa={id}
            itens={p.itens.map((i) => ({ id: i.id, numero: i.numero, descricao: i.descricao, semPreco: !i.preco_estimado }))}
          />
        </Card>
      )}
    </>
  );
}
