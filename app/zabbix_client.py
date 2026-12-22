import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)


def normalize_zabbix_endpoint(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("api_jsonrpc.php"):
        return url
    return f"{url}/api_jsonrpc.php"


class ZabbixError(RuntimeError):
    pass


class ZabbixClient:
    """Minimal async Zabbix JSON-RPC client supporting Bearer and body auth."""

    def __init__(
        self,
        url: str,
        api_token: str = "",
        auth_mode: str = "bearer",
        verify_ssl: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = (url or "").strip().rstrip("/")
        self.endpoint = normalize_zabbix_endpoint(self.base_url)
        self.api_token = (api_token or "").strip()
        self.auth_mode = (auth_mode or "bearer").strip().lower()
        self.verify_ssl = bool(verify_ssl)
        self.timeout = timeout
        self._req_id = 0

    async def call(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        with_auth: bool = True,
    ) -> Any:
        if not self.endpoint:
            raise ZabbixError("Не задан URL сервера Zabbix")
        self._req_id += 1
        payload: Dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": self._req_id,
        }
        headers = {"Content-Type": "application/json-rpc"}

        if with_auth and self.api_token:
            if self.auth_mode == "body":
                payload["auth"] = self.api_token
            else:
                headers["Authorization"] = f"Bearer {self.api_token}"

        try:
            async with httpx.AsyncClient(verify=self.verify_ssl, timeout=self.timeout) as client:
                resp = await client.post(self.endpoint, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise ZabbixError(f"Ошибка HTTP при обращении к Zabbix: {exc}") from exc
        except ValueError as exc:
            raise ZabbixError(f"Некорректный JSON-ответ от Zabbix: {exc}") from exc

        if "error" in data:
            err = data["error"]
            msg = err.get("message", "Zabbix API error")
            detail = err.get("data", "")
            raise ZabbixError(f"{msg}: {detail}".strip(": "))
        return data.get("result")

    async def test_connection(self, host_group: str = "") -> Dict[str, Any]:
        version = await self.call("apiinfo.version", {}, with_auth=False)
        params: Dict[str, Any] = {"countOutput": True}
        group_name = (host_group or "").strip()
        if group_name:
            group_ids = await self._resolve_group_ids(group_name)
            if group_ids:
                params["groupids"] = group_ids
            else:
                return {
                    "ok": True,
                    "version": str(version),
                    "host_count": 0,
                    "warning": f"Группа хостов «{group_name}» не найдена",
                }
        host_count = int(await self.call("host.get", params))
        return {
            "ok": True,
            "version": str(version),
            "host_count": host_count,
        }

    async def _resolve_group_ids(self, group_name: str) -> List[str]:
        groups = await self.call(
            "hostgroup.get",
            {"output": ["groupid", "name"], "filter": {"name": [group_name]}},
        )
        return [str(g["groupid"]) for g in (groups or [])]

    async def fetch_dashboard_snapshot(self, host_group: str = "") -> Dict[str, Any]:
        """Fetch hosts, key CPU/RAM/Disk metrics, and active problem triggers."""
        host_params: Dict[str, Any] = {
            "output": ["hostid", "host", "name", "status", "available", "error"],
            "selectInterfaces": ["interfaceid", "ip", "dns", "port", "type", "main", "available", "error"],
            "selectGroups": ["groupid", "name"],
            "filter": {"status": "0"},  # monitored only
        }
        group_name = (host_group or "").strip()
        if group_name:
            group_ids = await self._resolve_group_ids(group_name)
            if not group_ids:
                return {"hosts": [], "triggers": [], "group_warning": f"Группа «{group_name}» не найдена"}
            host_params["groupids"] = group_ids

        raw_hosts = await self.call("host.get", host_params) or []
        if not raw_hosts:
            return {"hosts": [], "triggers": []}

        host_ids = [str(h["hostid"]) for h in raw_hosts]

        # Fetch CPU, RAM, Disk, and agent.ping items in one batch
        items = await self.call(
            "item.get",
            {
                "output": ["itemid", "hostid", "name", "key_", "lastvalue", "units", "lastclock"],
                "hostids": host_ids,
                "search": {
                    "key_": [
                        "system.cpu.util",
                        "vm.memory.util",
                        "vm.memory.size[pavailable]",
                        "vfs.fs.size",
                        "vfs.fs.dependent.size",
                        "agent.ping",
                    ]
                },
                "searchByAny": True,
                "filter": {"status": "0"},
            },
        ) or []

        # Fetch active problem triggers
        raw_triggers = await self.call(
            "trigger.get",
            {
                "output": ["triggerid", "description", "priority", "lastchange", "value", "comments"],
                "hostids": host_ids,
                "selectHosts": ["hostid", "name"],
                "filter": {"value": 1, "status": 0},
                "only_true": True,
                "skipDependent": True,
                "monitored": True,
                "sortfield": "priority",
                "sortorder": "DESC",
            },
        ) or []

        # Organize items by host
        metrics_by_host: Dict[str, Dict[str, Any]] = {
            hid: {"cpu": None, "ram": None, "disks_map": {}, "agent_ping": None}
            for hid in host_ids
        }

        def _get_disk(m_dict: Dict[str, Any], mount: str, key: str, name: str) -> Dict[str, Any]:
            dmap = m_dict["disks_map"]
            if mount not in dmap:
                dmap[mount] = {
                    "mount": mount,
                    "used_pct": None,
                    "free_bytes": None,
                    "total_bytes": None,
                    "key": key,
                    "name": name or mount,
                }
            return dmap[mount]

        for item in items:
            hid = str(item["hostid"])
            if hid not in metrics_by_host:
                continue
            key = item.get("key_") or ""
            val = _safe_float(item.get("lastvalue"))
            if val is None:
                continue
            m = metrics_by_host[hid]

            if key == "agent.ping":
                m["agent_ping"] = int(val)
            elif key.startswith("system.cpu.util") and ("idle" in key):
                idle_cpu = max(0.0, min(100.0, 100.0 - val))
                if m["cpu"] is None:
                    m["cpu"] = round(idle_cpu, 1)
            elif key.startswith("system.cpu.util"):
                # Prefer total utilization if available
                if key in ("system.cpu.util", "system.cpu.util[]", "system.cpu.util[,avg1]"):
                    m["cpu"] = round(max(0.0, min(100.0, val)), 1)
                elif m["cpu"] is None:
                    m["cpu"] = round(max(0.0, min(100.0, val)), 1)
            elif key == "vm.memory.util":
                m["ram"] = round(max(0.0, min(100.0, val)), 1)
            elif key == "vm.memory.size[pavailable]" and m["ram"] is None:
                m["ram"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
            elif "vfs.fs.size[" in key or "vfs.fs.dependent.size[" in key:
                mount = _extract_mount(key)
                disk = _get_disk(m, mount, key, item.get("name") or mount)
                if ",pused]" in key:
                    disk["used_pct"] = round(max(0.0, min(100.0, val)), 1)
                elif ",pfree]" in key and disk["used_pct"] is None:
                    disk["used_pct"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
                elif ",free]" in key:
                    disk["free_bytes"] = max(0.0, val)
                elif ",total]" in key:
                    disk["total_bytes"] = max(0.0, val)

        hosts_out: List[Dict[str, Any]] = []
        hosts_map: Dict[str, Dict[str, Any]] = {}
        for h in raw_hosts:
            hid = str(h["hostid"])
            ifaces = h.get("interfaces") or []
            primary = next((i for i in ifaces if str(i.get("main")) == "1"), ifaces[0] if ifaces else {})
            ip = primary.get("ip") or primary.get("dns") or ""

            # Determine availability (Zabbix 6+ uses interface.available; older uses host.available)
            avail_raw = str(primary.get("available") if primary.get("available") is not None else h.get("available", "0"))
            agent_ping = metrics_by_host[hid]["agent_ping"]
            if avail_raw == "2" or agent_ping == 0:
                available = False
                avail_status = "down"
            elif avail_raw == "1" or agent_ping == 1:
                available = True
                avail_status = "up"
            else:
                available = None
                avail_status = "unknown"

            disks = sorted(
                metrics_by_host[hid]["disks_map"].values(),
                key=lambda d: d["used_pct"] if d["used_pct"] is not None else -1.0,
                reverse=True,
            )
            used_pcts = [d["used_pct"] for d in disks if d["used_pct"] is not None]
            max_disk = used_pcts[0] if used_pcts else None

            host_obj = {
                "hostid": hid,
                "host": h.get("host", ""),
                "name": h.get("name") or h.get("host", hid),
                "ip": ip,
                "groups": [g.get("name", "") for g in (h.get("groups") or [])],
                "available": available,
                "availability_status": avail_status,
                "error": primary.get("error") or h.get("error") or "",
                "cpu_pct": metrics_by_host[hid]["cpu"],
                "ram_pct": metrics_by_host[hid]["ram"],
                "disks": disks,
                "max_disk_pct": max_disk,
            }
            hosts_out.append(host_obj)
            hosts_map[hid] = host_obj

        triggers_out: List[Dict[str, Any]] = []
        for t in raw_triggers:
            thosts = t.get("hosts") or []
            hostid = str(thosts[0]["hostid"]) if thosts else ""
            host_info = hosts_map.get(hostid, {})
            triggers_out.append({
                "triggerid": str(t["triggerid"]),
                "hostid": hostid,
                "host_name": host_info.get("name") or (thosts[0].get("name", "") if thosts else ""),
                "host_ip": host_info.get("ip", ""),
                "description": t.get("description", ""),
                "priority": int(t.get("priority", 0)),
                "lastchange": int(t.get("lastchange", 0)),
            })

        hosts_out.sort(key=lambda x: (0 if x["availability_status"] == "down" else 1, x["name"].lower()))
        return {
            "hosts": hosts_out,
            "triggers": triggers_out,
        }


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val is None or val == "":
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _extract_mount(key: str) -> str:
    match = re.search(r"\[([^,\]]+)", key)
    return match.group(1) if match else key
