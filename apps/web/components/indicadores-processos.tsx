import { KpiCard, type IconName } from "@/design-system";
import type { PainelDeProcessos } from "@/lib/api";

import { endereco, type FiltrosDeProcessos } from "./processos-url";

const INDICADORES: { situacao: string; rotulo: string; campo: keyof PainelDeProcessos; icone: IconName; nota: string }[] = [
  { situacao: "andamento", rotulo: "Em andamento", campo: "andamento", icone: "folder-open", nota: "ainda sem todos os documentos aprovados" },
  { situacao: "em_revisao", rotulo: "Aguardando revisão", campo: "em_revisao", icone: "eye", nota: "documento gerado esperando conferência" },
  {
    situacao: "aguardando_precos",
    rotulo: "Aguardando pesquisa de preços",
    campo: "aguardando_precos",
    icone: "hourglass-medium",
    nota: "ETP e TR dependem do valor estimado",
  },
  { situacao: "concluido", rotulo: "Concluídos", campo: "concluido", icone: "check-circle", nota: "todos os documentos aprovados" },
];

/**
 * Os quatro indicadores, contados no banco sobre TODOS os processos que a
 * pessoa pode ver. Clicar filtra a lista; clicar de novo tira o filtro.
 */
export function IndicadoresDeProcessos({ painel, filtros = {} }: { painel: PainelDeProcessos; filtros?: FiltrosDeProcessos }) {
  return (
    <nav aria-label="Indicadores" className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4" data-testid="indicadores">
      {INDICADORES.map((i) => {
        const ativo = filtros.situacao === i.situacao;
        return (
          <KpiCard
            key={i.situacao}
            label={i.rotulo}
            value={String(painel[i.campo])}
            icon={i.icone}
            footnote={i.nota}
            href={endereco(filtros, { situacao: ativo ? undefined : i.situacao })}
            active={ativo}
          />
        );
      })}
    </nav>
  );
}
