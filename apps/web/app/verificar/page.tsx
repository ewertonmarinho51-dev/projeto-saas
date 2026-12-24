import { redirect } from "next/navigation";

import { ConsultaDeCodigo } from "@/components/consulta-de-codigo";
import { cabecalho, metadados, RODAPE } from "@/components/site";
import { codigoParaEndereco } from "@/components/verificacao";
import { PublicFeature, PublicGrid, PublicPage, PublicSection } from "@/design-system";

export const metadata = metadados("/verificar");

export default async function Verificar({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { codigo } = await searchParams;
  const limpo = codigoParaEndereco(codigo);
  if (limpo) redirect(`/verificar/${limpo}`);

  return (
    <PublicPage
      header={cabecalho("/verificar")}
      footer={RODAPE}
      eyebrow="Verificação de autenticidade"
      title="Confira um relatório de pesquisa de preços"
      lead="Digite o código impresso no documento ou aponte a câmera para o QR Code. Não é preciso ter conta."
    >
      <PublicSection title="Consultar pelo código" narrow>
        <ConsultaDeCodigo erro={codigo !== undefined ? "Digite o código impresso no documento." : undefined} />
      </PublicSection>
      <PublicSection muted title="O que a verificação informa">
        <PublicGrid>
          <PublicFeature icon="seal-check" title="Situação do documento">
            Se a emissão está válida, se foi substituída por outra versão da pesquisa ou se foi revogada pelo órgão.
          </PublicFeature>
          <PublicFeature icon="shield-check" title="Integridade do arquivo">
            Se o arquivo que você recebeu é idêntico ao emitido. O cálculo é feito no seu aparelho, sem envio.
          </PublicFeature>
          <PublicFeature icon="info" title="O que ela não é">
            Não é assinatura digital ICP-Brasil nem certificação jurídica. Confirma o registro da emissão no Gov Conect.
          </PublicFeature>
        </PublicGrid>
      </PublicSection>
    </PublicPage>
  );
}
