import type { Metadata } from "next";

import { ConferirArquivo } from "@/components/conferir-arquivo";
import { ConsultaDeCodigo } from "@/components/consulta-de-codigo";
import { cabecalho, RODAPE } from "@/components/site";
import { codigoParaEndereco, hashLegivel, momento, SITUACAO, tamanhoLegivel, TIPO_DE_RELATORIO } from "@/components/verificacao";
import { Alert, Badge, buttonClasses, DataList, Icon, PublicPage, PublicSection } from "@/design-system";
import { consultarVerificacao, type RelatorioVerificado } from "@/lib/verificacao";

// Página de UM documento: fora dos buscadores, e sem o código no título.
export const metadata: Metadata = {
  title: { absolute: "Resultado da verificação — Gov Conect" },
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};
export const dynamic = "force-dynamic";

function Situacao({ r }: { r: RelatorioVerificado }) {
  if (r.situacao === "revogado") {
    return (
      <Alert variant="error" title="Documento revogado">
        O órgão revogou esta emissão em {momento(r.revogado_em)}. Não use este documento; procure o órgão emissor.
      </Alert>
    );
  }
  if (r.situacao === "substituido") {
    return (
      <Alert variant="warning" title="Documento substituído">
        Este documento é autêntico, mas a pesquisa teve uma emissão com outro resultado em {momento(r.substituido_em)}. Peça ao
        órgão a versão atual.
      </Alert>
    );
  }
  return (
    <Alert variant="success" title="Documento válido">
      Há uma emissão registrada com este código, e ela está em vigor. Confira abaixo se o arquivo que você tem é o mesmo.
    </Alert>
  );
}

const SEM_RESULTADO = {
  inexistente: {
    titulo: "Código não encontrado",
    variante: "error",
    texto:
      "Nenhum relatório foi registrado com este código. Confira os 16 caracteres impressos no documento. Se estiverem certos, não há registro desta emissão: procure o órgão antes de usar o documento.",
  },
  indisponivel: {
    titulo: "Verificação indisponível",
    variante: "warning",
    texto: "Não foi possível consultar o registro agora. Isto não diz nada sobre o documento: tente de novo em instantes.",
  },
  limite: {
    titulo: "Muitas consultas seguidas",
    variante: "warning",
    texto: "Aguarde um minuto e tente de novo.",
  },
} as const;

export default async function Resultado({ params }: { params: Promise<{ codigo: string }> }) {
  const codigo = codigoParaEndereco((await params).codigo);
  const consulta = codigo ? await consultarVerificacao(codigo) : ({ estado: "inexistente" } as const);

  if (consulta.estado !== "encontrado") {
    const s = SEM_RESULTADO[consulta.estado];
    return (
      <PublicPage
        header={cabecalho("/verificar")}
        footer={RODAPE}
        parent={{ label: "Verificar relatório", href: "/verificar" }}
        title={s.titulo}
      >
        <PublicSection title="Consultar outro código" narrow>
          <div data-testid="situacao" data-situacao={consulta.estado}>
            <Alert variant={s.variante}>{s.texto}</Alert>
          </div>
          <ConsultaDeCodigo valor={codigo} />
        </PublicSection>
      </PublicPage>
    );
  }

  const r = consulta.relatorio;
  const s = SITUACAO[r.situacao];
  return (
    <PublicPage
      header={cabecalho("/verificar")}
      footer={RODAPE}
      parent={{ label: "Verificar relatório", href: "/verificar" }}
      eyebrow="Pesquisa de preços"
      title={TIPO_DE_RELATORIO[r.tipo] ?? "Relatório"}
      lead={r.orgao}
    >
      <PublicSection title="Situação" narrow>
        <div className="grid gap-6" data-testid="situacao" data-situacao={r.situacao}>
          <Situacao r={r} />
          <DataList
            items={[
              { label: "Situação", value: <Badge variant={s.variante} icon={s.icone}>{s.rotulo}</Badge> },
              { label: "Código", value: <span className="gc-mono">{r.codigo}</span> },
              { label: "Órgão", value: r.orgao },
              { label: "Emitido em", value: `${momento(r.emitido_em)} (horário de Brasília)` },
              { label: "Emissão", value: `Nº ${r.numero}, versão ${r.versao} da pesquisa` },
              { label: "Arquivo", value: `${r.formato.toUpperCase()}, ${tamanhoLegivel(r.tamanho)}` },
              { label: "Identificador do resultado", value: <span className="gc-mono">{r.identificador}</span> },
              { label: "SHA-256 do arquivo", value: <span className="gc-mono break-words">{hashLegivel(r.sha256)}</span> },
            ]}
          />
          {r.download && (
            <a className={`${buttonClasses({ variant: "secondary", size: "lg" })} justify-self-start`} href={`/verificar/${codigo}/arquivo`} download>
              <Icon name="download-simple" />
              Baixar o arquivo original
            </a>
          )}
        </div>
      </PublicSection>
      <PublicSection
        muted
        narrow
        title="O arquivo é o mesmo?"
        lead="Um código pode ser copiado para outro documento. Só a conferência do arquivo prova que o conteúdo não mudou."
      >
        <ConferirArquivo esperado={r.sha256} formato={r.formato} />
      </PublicSection>
      <PublicSection title="Alcance desta verificação" narrow>
        <p>
          Esta página confirma o registro da emissão no Gov Conect. Não é assinatura digital ICP-Brasil nem certificação
          jurídica, e não avalia os preços do relatório.
        </p>
      </PublicSection>
    </PublicPage>
  );
}
