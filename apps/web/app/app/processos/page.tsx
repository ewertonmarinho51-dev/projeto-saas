import type { Metadata } from "next";
import { cache, Suspense } from "react";

import { EsqueletoDeLista, EsqueletoDeIndicadores } from "@/components/esqueletos";
import { FormularioDeProcesso } from "@/components/form-processo";
import { IndicadoresDeProcessos } from "@/components/indicadores-processos";
import {
  consultaDaApi,
  endereco,
  ETAPAS,
  filtrosAtivos,
  lerFiltros,
  paginaAnterior,
  PERIODOS,
  proximaPagina,
  semFiltros,
  SITUACOES,
  temFiltro,
  type Busca,
  type FiltrosDeProcessos,
} from "@/components/processos-url";
import { TabelaDeProcessos } from "@/components/tabela-processos";
import { Alert, Button, Card, Checkbox, EmptyState, Field, Input, PageHead, Select, Tag } from "@/design-system";
import { chamarApi, type Modulos, type Pagina, type PainelDeProcessos, type Processo } from "@/lib/api";

import { criarProcesso } from "./acoes";

export const metadata: Metadata = { title: "Processos" };

/** Uma leitura por requisição: serve aos indicadores e à lista de unidades. */
const painel = cache(async (): Promise<PainelDeProcessos | null> =>
  chamarApi<PainelDeProcessos>("/processos/painel")
    .then((r) => r.dados)
    .catch(() => null),
);

export default async function Processos({ searchParams }: { searchParams: Promise<Busca> }) {
  const filtros = lerFiltros(await searchParams);
  const consulta = consultaDaApi(filtros);
  return (
    <>
      <PageHead
        title="Processos"
        desc="Os processos de contratação que você pode ver, com o andamento de cada documento."
        actions={
          <Button icon="plus" href="#novo">
            Novo processo
          </Button>
        }
      />

      <Suspense fallback={<EsqueletoDeIndicadores />}>
        <Indicadores filtros={filtros} />
      </Suspense>

      <Suspense fallback={null}>
        <Filtros filtros={filtros} />
      </Suspense>

      <Suspense key={consulta} fallback={<EsqueletoDeLista />}>
        <Lista consulta={consulta} filtros={filtros} />
      </Suspense>

      <Card
        id="novo"
        title="Novo processo"
        subtitle="O município e a secretaria vêm da sua conta. Os documentos vêm depois."
        divided
        className="scroll-mt-20"
      >
        <div className="max-w-xl">
          <FormularioDeProcesso
            acao={criarProcesso}
            rotuloDoBotao="Criar processo"
            ocultos={{ chave: `web-${crypto.randomUUID()}` }}
          />
        </div>
      </Card>
    </>
  );
}

async function Indicadores({ filtros }: { filtros: FiltrosDeProcessos }) {
  const numeros = await painel();
  if (numeros) return <IndicadoresDeProcessos painel={numeros} filtros={filtros} />;
  return (
    <Alert
      variant="warning"
      title="Os indicadores não carregaram"
      actions={
        <Button size="sm" variant="secondary" icon="arrow-clockwise" href={endereco(filtros)} reloadDocument>
          Tentar novamente
        </Button>
      }
    >
      A lista abaixo continua valendo.
    </Alert>
  );
}

/** Formulário GET: funciona sem JavaScript, e quem filtra é o banco. */
async function Filtros({ filtros: f }: { filtros: FiltrosDeProcessos }) {
  const unidades = (await painel())?.unidades ?? [];
  const todas = { value: "", label: "Todas" };
  // Unidade da URL que não está na lista (inativa): continua escolhida.
  const daUrl = f.unidade && !unidades.some((u) => u.id === f.unidade) ? [{ value: f.unidade, label: "Outra unidade" }] : [];
  const ativos = filtrosAtivos(f, unidades);
  return (
    <div className="grid gap-3">
      <form
        // Remonta com a URL: `defaultValue` não acompanha a navegação sozinho.
        key={endereco(f)}
        role="search"
        method="get"
        action="/app/processos"
        className="grid items-end gap-3 sm:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(4,minmax(0,1fr))]"
      >
        {f.ordenar && <input type="hidden" name="ordenar" value={f.ordenar} />}
        {f.direcao && <input type="hidden" name="direcao" value={f.direcao} />}
        <Field label="Buscar processos" htmlFor="busca-processos" className="min-w-0 sm:col-span-2 xl:col-span-1">
          <Input
            id="busca-processos"
            name="q"
            type="search"
            icon="magnifying-glass"
            defaultValue={f.q ?? ""}
            maxLength={100}
            placeholder="Nome, órgão ou objeto"
          />
        </Field>
        <Field label="Situação" htmlFor="filtro-situacao">
          <Select id="filtro-situacao" name="situacao" defaultValue={f.situacao ?? ""} options={[todas, ...SITUACOES]} />
        </Field>
        <Field label="Etapa" htmlFor="filtro-etapa">
          <Select id="filtro-etapa" name="etapa" defaultValue={f.etapa ?? ""} options={[todas, ...ETAPAS]} />
        </Field>
        <Field label="Unidade" htmlFor="filtro-unidade">
          <Select
            id="filtro-unidade"
            name="unidade"
            defaultValue={f.unidade ?? ""}
            options={[todas, ...daUrl, ...unidades.map((u) => ({ value: u.id, label: u.nome }))]}
          />
        </Field>
        <Field label="Atualizado" htmlFor="filtro-periodo">
          <Select
            id="filtro-periodo"
            name="periodo"
            defaultValue={f.periodo ?? ""}
            options={[{ value: "", label: "Qualquer data" }, ...PERIODOS]}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-4 sm:col-span-2 xl:col-span-5">
          <Checkbox name="meus" value="1" defaultChecked={!!f.meus} label="Só os que eu abri" />
          <Button type="submit" variant="secondary">
            Buscar
          </Button>
        </div>
      </form>
      {ativos.length > 0 && (
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filtros ativos">
          {ativos.map((a) => (
            <Tag key={a.chave} keyLabel={a.chave} label={a.valor} active removeHref={a.sem} />
          ))}
          <Button variant="ghost" size="sm" href={semFiltros(f)}>
            Limpar filtros
          </Button>
        </div>
      )}
    </div>
  );
}

/** A tabela e a paginação: a leitura do banco, fora do caminho do cabeçalho. */
async function Lista({ consulta, filtros: f }: { consulta: string; filtros: FiltrosDeProcessos }) {
  const [{ dados }, modulos] = await Promise.all([
    chamarApi<Pagina<Processo>>(`/processos?${consulta}`),
    // Módulo opcional: falha aqui só esconde o atalho do menu de linha.
    chamarApi<Modulos>("/modulos")
      .then((r) => r.dados)
      .catch((): Modulos => ({ consolidar_demandas: false })),
  ]);
  const filtrada = temFiltro(f);
  return (
    <Card
      flush
      footer={
        (f.cursor || dados.proximo_cursor) && (
          <nav aria-label="Páginas" className="flex w-full flex-wrap justify-between gap-3">
            {f.cursor ? (
              <Button size="sm" variant="secondary" icon="arrow-left" href={paginaAnterior(f)}>
                Anterior
              </Button>
            ) : (
              <span />
            )}
            {dados.proximo_cursor && (
              <Button size="sm" variant="secondary" iconRight="arrow-right" href={proximaPagina(f, dados.proximo_cursor)}>
                Próxima
              </Button>
            )}
          </nav>
        )
      }
    >
      {dados.itens.length > 0 ? (
        <TabelaDeProcessos processos={dados.itens} consolidar={modulos.consolidar_demandas} filtros={f} />
      ) : (
        <EmptyState
          icon={filtrada ? "magnifying-glass" : undefined}
          title={
            f.q
              ? `Nenhum processo com “${f.q}”.`
              : filtrada
                ? "Nenhum processo com estes filtros."
                : f.cursor
                  ? "Não há mais processos."
                  : "Nenhum processo ainda."
          }
          description={
            filtrada
              ? "A busca olha todos os processos que você pode ver, não só esta página."
              : f.cursor
                ? undefined
                : "Comece registrando o órgão e o objeto da contratação, logo abaixo."
          }
          actions={
            filtrada && (
              <Button variant="secondary" href={semFiltros(f)}>
                Limpar busca
              </Button>
            )
          }
        />
      )}
    </Card>
  );
}
