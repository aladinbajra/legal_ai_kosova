"use client";

import { useCallback, useEffect, useState } from "react";
import type { Citation } from "@/lib/types";

export interface UseCitationPanelReturn {
  activeCitation: Citation | null;
  isOpen:         boolean;
  open:           (citation: Citation) => void;
  close:          () => void;
  toggle:         (citation: Citation) => void;
}

export function useCitationPanel(): UseCitationPanelReturn {
  const [activeCitation, setActiveCitation] = useState<Citation | null>(null);

  const open = useCallback((citation: Citation) => {
    setActiveCitation(citation);
  }, []);

  const close = useCallback(() => {
    setActiveCitation(null);
  }, []);

  const toggle = useCallback((citation: Citation) => {
    setActiveCitation((prev) =>
      prev?.id === citation.id ? null : citation
    );
  }, []);

  // Close on Escape key
  useEffect(() => {
    if (!activeCitation) return;

    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, [activeCitation, close]);

  return {
    activeCitation,
    isOpen: activeCitation !== null,
    open,
    close,
    toggle,
  };
}
