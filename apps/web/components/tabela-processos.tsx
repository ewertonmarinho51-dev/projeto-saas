"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";

import { Button, DataTable, IconButton, Menu, StatusBadge, TableContainer, type MenuItem } from "@/design-system";
import type { Processo } from "@/lib/api";

import { endereco, type FiltrosDeProcessos } from "./processos-url";
import { situacaoDoProcesso, STATUS } from "./situacao";

const DATA = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short", timeZone: "America/Sao_Paulo" });

/**
 * Tabela de processos (ProcessesScreen do ui_kit). Ordem, situação,
 * etapa e progresso vêm da API como estão: ordenar troca a URL e quem
 * ordena é o banco, sobre tudo, nunca só a página carregada.
 *
 * O menu de linha só tem ação que existe: abrir, dados da demanda e
 * consolidar demandas (com o módulo ligado). Excluir não aparece: a API
 * não exclui processo (a 0020 não dá DELETE a quem está logado).
 */
export function TabelaDeProcessos({
  processos,
  consolidar,
  filtros,
}: {
  processos: Processo[];
  consolidar: boolean;
  filtros: FiltrosDeProcessos;
}) {
  const router = useRouter();
  const acoes = (p: Processo): MenuItem[] => [
    { label: "Abrir processo", icon: "arrow-right", onSelect: () => router.push(`/app/processos/${p.id}`) },
    { label: "Dados da demanda", icon: "pencil-simple", onSelect: () => router.push(`/app/processos/${p.id}/formulario`) },
    ...(consolidar
      ? [{ label: "Consolidar demandas", icon: "tray", onSelect: () => router.push(`/app/processos/${p.id}/demandas`) } as MenuItem]
      : []),
  ];
  const pedeAcao = (p: Processo) => p.status === STATUS.emRevisao || p.status === STATUS.aguardandoPrecos;
  return (
    <TableContainer>
      <DataTable
        caption="Processos do órgão"
        stack
        minWidth="calc(var(--space-16) * 12)"
        rows={processos.map((p) => ({ ...p, _attention: pedeAcao(p) }))}
        sort={{ key: filtros.ordenar ?? "atualizado", dir: filtros.direcao ?? "desc" }}
        onSort={(s) =>
          router.push(endereco(filtros, { ordenar: s.key as "nome" | "atualizado", direcao: s.dir }), { scroll: false })
        }
        columns={[
          {
            key: "nome",
            label: "Processo",
            sortable: true,
            render: (p) => (
              <>
                <Link prefetch={false} href={`/app/processos/${p.id}`} className="font-[number:var(--weight-medium)] text-texto no-underline hover:underline">
                  {p.nome_exibido}
                </Link>
                <span className="gc-table__sub">{p.orgao}</span>
              </>
            ),
          },
          { key: "unidade", label: "Unidade", render: (p) => p.unidade || "Não informada" },
          {
            key: "etapa",
            label: "Etapa atual",
            render: (p) => (
              <>
                {p.etapa}
                <span className="gc-table__sub">
                  {p.progresso.feitos} de {p.progresso.total} documentos aprovados
                </span>
              </>
            ),
          },
          {
            key: "atualizado",
            label: "Atualizado",
            sortable: true,
            render: (p) => (
              <span className="gc-num whitespace-nowrap">{p.atualizado_em ? DATA.format(new Date(p.atualizado_em)) : "—"}</span>
            ),
          },
          {
            key: "status",
            label: "Situação",
            render: (p) => (
              <>
                <StatusBadge status={situacaoDoProcesso(p.status)} label={p.status} size="sm" />
                {pedeAcao(p) && <span className="gc-table__sub">Precisa de ação</span>}
              </>
            ),
          },
          {
            key: "acao",
            label: "Ação",
            render: (p) => (
              <Button size="sm" variant={pedeAcao(p) ? "primary" : "secondary"} href={`/app/processos/${p.id}`} aria-label={`${pedeAcao(p) ? "Continuar" : "Abrir"} ${p.nome_exibido}`}>
                {pedeAcao(p) ? "Continuar" : "Abrir"}
              </Button>
            ),
          },
          {
            key: "acoes",
            label: <span className="gc-sr-only">Ações</span>,
            width: "var(--space-12)",
            render: (p) => (
              <Menu
                align="end"
                trigger={({ toggle }) => (
                  <IconButton size="sm" icon="dots-three-vertical" label={`Mais ações: ${p.nome_exibido}`} onClick={toggle} />
                )}
                items={acoes(p)}
              />
            ),
          },
        ]}
      />
    </TableContainer>
  );
}
