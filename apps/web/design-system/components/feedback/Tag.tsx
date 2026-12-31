import Link from "next/link";
import type { ReactNode } from "react";

import { cx } from "../../lib/cx";
import { Icon } from "../core/Icon";

export interface TagProps {
  label?: ReactNode;
  /** Ex.: "Fonte" em "Fonte: PNCP". */
  keyLabel?: ReactNode;
  onRemove?: () => void;
  /** Remover por endereço: o filtro mora na URL. */
  removeHref?: string;
  active?: boolean;
  children?: ReactNode;
}

/** Filtro aplicado, removível ("Fonte: PNCP ×"), acima da tabela filtrada. */
export function Tag({ label, keyLabel, onRemove, removeHref, active, children }: TagProps) {
  const nome = `Remover filtro ${typeof label === "string" ? label : ""}`.trim();
  return (
    <span className={cx("gc-tag", !onRemove && !removeHref && "gc-tag--static", active && "gc-tag--active")}>
      {keyLabel && <span className="gc-tag__key">{keyLabel}:</span>}
      {label ?? children}
      {onRemove && (
        <button
          type="button"
          className="gc-tag__remove"
          aria-label={nome}
          onClick={onRemove}
        >
          <Icon name="x" size={12} />
        </button>
      )}
      {removeHref && (
        <Link prefetch={false} scroll={false} href={removeHref} className="gc-tag__remove" aria-label={nome}>
          <Icon name="x" size={12} />
        </Link>
      )}
    </span>
  );
}
