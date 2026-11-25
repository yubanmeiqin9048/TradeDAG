import { useEffect, useState } from "react";

export const ROUTES = ["pending", "workflows", "formulas", "units", "execution", "system"] as const;
export type Route = (typeof ROUTES)[number];

function parse(hash: string): Route {
  const id = hash.replace(/^#\/?/, "").split("/")[0];
  return (ROUTES as readonly string[]).includes(id) ? (id as Route) : "pending";
}

/** 基于 hash 的路由：静态托管无需服务端回退，刷新后停留在当前页。 */
export function useRoute(): Route {
  const [route, setRoute] = useState(() => parse(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
