import { useEffect, useState } from "react";

/** 每秒更新的当前时间（毫秒），用于时钟与倒计时。 */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}
