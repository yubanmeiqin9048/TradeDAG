import { useCallback, useState } from "react";

/** 在卡片首次进入视口后保持开启，滚出视口时不丢弃数据。 */
export function useVisibleOnce<T extends HTMLElement>() {
  const [visible, setVisible] = useState(() => typeof IntersectionObserver === "undefined");
  const ref = useCallback((node: T | null) => {
    if (!node || visible) return;
    let observing = true;
    const observer = new IntersectionObserver((entries) => {
      if (observing && entries.some((entry) => entry.isIntersecting)) setVisible(true);
    });
    observer.observe(node);
    return () => {
      observing = false;
      observer.disconnect();
    };
  }, [visible]);
  return { ref, visible };
}
