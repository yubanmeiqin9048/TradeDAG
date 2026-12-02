import { useEffect, useState } from "react";

export const ROUTES = ["pending", "workflows", "formulas", "units", "execution", "system"] as const;
export type Route = (typeof ROUTES)[number];

function parse(hash: string) {
  const [id, collection, resourceId] = hash.replace(/^#\/?/, "").split("/");
  const route = (ROUTES as readonly string[]).includes(id) ? (id as Route) : "pending";
  return {
    route,
    planId: id === "pending" && collection === "plans" ? resourceId : undefined,
    orderId: id === "execution" && collection === "orders" ? resourceId : undefined,
  };
}

/** 基于 hash 的路由：静态托管无需服务端回退，刷新后停留在当前页。 */
export function useRoute() {
  const [route, setRoute] = useState(() => parse(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}
