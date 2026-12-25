import logging
import re
import time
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
                        "vfs.fs.pused",
                        "vfs.fs.total",
                        "vfs.fs.used",
                        "agent.ping",
                        "icmpping",
                        "system.uptime",
                        "system.uname",
                        "system.descr",
                    ]
                },
                "searchByAny": True,
                "filter": {"status": "0", "state": "0"},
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
            hid: {"cpu": None, "ram": None, "disks_map": {}, "agent_ping": None, "uptime_sec": None, "uname": ""}
            for hid in host_ids
        }

        def _get_disk(m_dict: Dict[str, Any], mount: str, key: str, name: str) -> Dict[str, Any]:
            dmap = m_dict["disks_map"]
            if mount not in dmap:
                dmap[mount] = {
                    "mount": mount,
                    "used_pct": None,
                    "used_bytes": None,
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
            m = metrics_by_host[hid]

            if key == "system.uname" or key.startswith("system.descr["):
                raw_u = item.get("lastvalue")
                if raw_u:
                    m["uname"] = str(raw_u)
                continue
            if val is None:
                continue

            if key == "agent.ping" or key == "icmpping":
                m["agent_ping"] = int(val)
            elif key == "system.uptime" or key.startswith("system.uptime["):
                if "hrSystemUptime" in key or m.get("_uptime_key", "") != "hrSystemUptime":
                    m["uptime_sec"] = int(val)
                    if "hrSystemUptime" in key:
                        m["_uptime_key"] = "hrSystemUptime"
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
            elif key == "vm.memory.util" or key.startswith("vm.memory.util["):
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
                elif ",used]" in key:
                    disk["used_bytes"] = max(0.0, val)
                elif ",total]" in key:
                    disk["total_bytes"] = max(0.0, val)
            elif key.startswith("vfs.fs.pused[") or key.startswith("vfs.fs.total[") or key.startswith("vfs.fs.used["):
                mount = _extract_snmp_mount(item.get("name") or "", key)
                disk = _get_disk(m, mount, key, item.get("name") or mount)
                if key.startswith("vfs.fs.pused["):
                    disk["used_pct"] = round(max(0.0, min(100.0, val)), 1)
                elif key.startswith("vfs.fs.total["):
                    disk["total_bytes"] = max(0.0, val)
                elif key.startswith("vfs.fs.used["):
                    disk["used_bytes"] = max(0.0, val)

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

            disks = []
            for d in metrics_by_host[hid]["disks_map"].values():
                if d["free_bytes"] is None and d["total_bytes"] is not None:
                    if d["used_bytes"] is not None:
                        d["free_bytes"] = max(0.0, d["total_bytes"] - d["used_bytes"])
                    elif d["used_pct"] is not None:
                        d["free_bytes"] = max(0.0, d["total_bytes"] * (1.0 - d["used_pct"] / 100.0))
                if d["used_bytes"] is None and d["total_bytes"] is not None and d["free_bytes"] is not None:
                    d["used_bytes"] = max(0.0, d["total_bytes"] - d["free_bytes"])
                if d["used_pct"] is None and d["total_bytes"] and d["used_bytes"] is not None:
                    d["used_pct"] = round(max(0.0, min(100.0, (d["used_bytes"] / d["total_bytes"]) * 100.0)), 1)
                disks.append(d)
            disks.sort(key=lambda d: d["used_pct"] if d["used_pct"] is not None else -1.0, reverse=True)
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
                "uptime_sec": metrics_by_host[hid]["uptime_sec"],
                "os_type": _detect_os_type(
                    h.get("name") or h.get("host", ""),
                    [g.get("name", "") for g in (h.get("groups") or [])],
                    metrics_by_host[hid]["uname"],
                ),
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

        triggers_out.sort(key=lambda x: (-int(x.get("lastchange") or 0), -int(x.get("priority") or 0)))
        hosts_out.sort(key=lambda x: (0 if x["availability_status"] == "down" else 1, x["name"].lower()))
        return {
            "hosts": hosts_out,
            "triggers": triggers_out,
        }

    async def fetch_host_details(self, hostid: str, hours: int = 24) -> Dict[str, Any]:
        """Fetch full metrics, all disks, active triggers, and time-series history for one host."""
        hours = max(1, min(int(hours or 24), 168))
        raw_hosts = await self.call(
            "host.get",
            {
                "output": ["hostid", "host", "name", "status", "available", "error"],
                "hostids": [str(hostid)],
                "selectInterfaces": ["interfaceid", "ip", "dns", "port", "type", "main", "available", "error"],
                "selectGroups": ["groupid", "name"],
            },
        ) or []
        if not raw_hosts:
            raise ZabbixError(f"Хост {hostid} не найден")

        h = raw_hosts[0]
        ifaces = h.get("interfaces") or []
        primary = next((i for i in ifaces if str(i.get("main")) == "1"), ifaces[0] if ifaces else {})
        ip = primary.get("ip") or primary.get("dns") or ""

        # Fetch all monitored items for this host (filtered by useful keys afterwards)
        items = await self.call(
            "item.get",
            {
                "output": ["itemid", "name", "key_", "lastvalue", "units", "value_type", "lastclock"],
                "hostids": [str(hostid)],
                "filter": {"status": "0", "state": "0"},
            },
        ) or []

        # Parse system info, CPU/RAM/Load, network, and all disks
        cpu_item: Optional[Dict[str, Any]] = None
        cpu_idle_item: Optional[Dict[str, Any]] = None
        ram_util_item: Optional[Dict[str, Any]] = None
        ram_pavail_item: Optional[Dict[str, Any]] = None
        load_1_item: Optional[Dict[str, Any]] = None
        disk_io_chart_items: Dict[str, Tuple[Dict[str, Any], bool]] = {}

        summary: Dict[str, Any] = {
            "cpu_pct": None,
            "ram_pct": None,
            "ram_total_bytes": None,
            "ram_available_bytes": None,
            "ram_used_bytes": None,
            "swap_total_bytes": None,
            "swap_free_bytes": None,
            "swap_used_bytes": None,
            "swap_pct": None,
            "load_1": None,
            "load_5": None,
            "load_15": None,
            "cpu_queue": None,
            "disk_io_pct": None,
            "uptime_sec": None,
            "agent_ping": None,
            "agent_version": "",
            "os": "",
            "uname": "",
            "hostname": "",
        }
        disks_map: Dict[str, Dict[str, Any]] = {}
        disk_space_chart_items: Dict[str, Dict[str, Any]] = {}
        disk_io_map: Dict[str, Dict[str, Any]] = {}
        net_map: Dict[str, Dict[str, Any]] = {}
        net_chart_items: Dict[str, Dict[str, Optional[Dict[str, Any]]]] = {}
        services_list: List[Dict[str, Any]] = []
        all_numeric_metrics: List[Dict[str, Any]] = []

        def _get_disk_io(dev: str) -> Dict[str, Any]:
            if dev not in disk_io_map:
                disk_io_map[dev] = {
                    "device": dev,
                    "util_pct": None,
                    "read_bps": None,
                    "write_bps": None,
                    "read_iops": None,
                    "write_iops": None,
                    "read_await_ms": None,
                    "write_await_ms": None,
                    "queue": None,
                }
            return disk_io_map[dev]

        for item in items:
            key = item.get("key_") or ""
            raw_val = item.get("lastvalue")
            val = _safe_float(raw_val)

            if key == "agent.ping" or key == "icmpping":
                if val is not None:
                    summary["agent_ping"] = int(val)
            elif key == "agent.version" and raw_val:
                summary["agent_version"] = str(raw_val)
            elif key in ("system.sw.os", "system.sw.os[full]", "system.sw.os[name]") and raw_val and not summary["os"]:
                summary["os"] = str(raw_val)
            elif (key == "system.uname" or key.startswith("system.descr[")) and raw_val and not summary["uname"]:
                summary["uname"] = str(raw_val)
            elif key in ("system.hostname", "agent.hostname", "system.name") and raw_val and not summary["hostname"]:
                summary["hostname"] = str(raw_val)
            elif (key == "system.uptime" or key.startswith("system.uptime[")) and val is not None:
                if "hrSystemUptime" in key or not summary.get("_uptime_hr"):
                    summary["uptime_sec"] = int(val)
                    if "hrSystemUptime" in key:
                        summary["_uptime_hr"] = True
            elif key.startswith("system.cpu.util"):
                if val is not None:
                    if "idle" in key:
                        if cpu_idle_item is None:
                            cpu_idle_item = item
                        if summary["cpu_pct"] is None:
                            summary["cpu_pct"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
                    else:
                        if key in ("system.cpu.util", "system.cpu.util[]", "system.cpu.util[,avg1]") or cpu_item is None:
                            cpu_item = item
                            summary["cpu_pct"] = round(max(0.0, min(100.0, val)), 1)
            elif (key == "vm.memory.util" or key.startswith("vm.memory.util[")) and val is not None:
                ram_util_item = item
                summary["ram_pct"] = round(max(0.0, min(100.0, val)), 1)
            elif key == "vm.memory.size[pavailable]" and val is not None:
                ram_pavail_item = item
                if summary["ram_pct"] is None:
                    summary["ram_pct"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
            elif (key == "vm.memory.size[total]" or key.startswith("vm.memory.total[")) and val is not None:
                summary["ram_total_bytes"] = max(0.0, val)
            elif (key == "vm.memory.size[available]" or key.startswith("vm.memory.available[")) and val is not None:
                summary["ram_available_bytes"] = max(0.0, val)
            elif key == "vm.memory.size[used]" and val is not None:
                summary["ram_used_bytes"] = max(0.0, val)
            elif (key == "system.swap.size[,total]" or key.startswith("system.swap.total[")) and val is not None:
                summary["swap_total_bytes"] = max(0.0, val)
            elif (key == "system.swap.size[,free]" or key.startswith("system.swap.free[")) and val is not None:
                summary["swap_free_bytes"] = max(0.0, val)
            elif (key == "system.swap.size[,pfree]" or key.startswith("system.swap.pfree[")) and val is not None:
                summary["swap_pct"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
            elif "\\paging file(_total)\\% usage" in key.lower() and val is not None:
                summary["swap_pct"] = round(max(0.0, min(100.0, val)), 1)
            elif "processor queue length" in key.lower() and val is not None:
                summary["cpu_queue"] = round(val, 2)
            elif key.startswith("system.cpu.load[") or key.startswith("system.cpu.load.avg"):
                if val is not None:
                    if ",avg1]" in key or key.startswith("system.cpu.load.avg1["):
                        load_1_item = item
                        summary["load_1"] = round(val, 2)
                    elif ",avg5]" in key or key.startswith("system.cpu.load.avg5["):
                        summary["load_5"] = round(val, 2)
                    elif ",avg15]" in key or key.startswith("system.cpu.load.avg15["):
                        summary["load_15"] = round(val, 2)
            elif "vfs.fs.size[" in key or "vfs.fs.dependent.size[" in key:
                if val is not None:
                    mount = _extract_mount(key)
                    if mount not in disks_map:
                        disks_map[mount] = {
                            "mount": mount,
                            "used_pct": None,
                            "used_bytes": None,
                            "free_bytes": None,
                            "total_bytes": None,
                            "name": item.get("name") or mount,
                        }
                    d = disks_map[mount]
                    if ",pused]" in key:
                        d["used_pct"] = round(max(0.0, min(100.0, val)), 1)
                        disk_space_chart_items[mount] = {"item": item, "mode": "used_pct"}
                    elif ",pfree]" in key and d["used_pct"] is None:
                        d["used_pct"] = round(max(0.0, min(100.0, 100.0 - val)), 1)
                        if mount not in disk_space_chart_items:
                            disk_space_chart_items[mount] = {"item": item, "mode": "pfree"}
                    elif ",free]" in key:
                        d["free_bytes"] = max(0.0, val)
                    elif ",used]" in key:
                        d["used_bytes"] = max(0.0, val)
                    elif ",total]" in key:
                        d["total_bytes"] = max(0.0, val)
            elif (key.startswith("vfs.fs.pused[") or key.startswith("vfs.fs.total[") or key.startswith("vfs.fs.used[")) and val is not None:
                mount = _extract_snmp_mount(item.get("name") or "", key)
                if mount not in disks_map:
                    disks_map[mount] = {
                        "mount": mount,
                        "used_pct": None,
                        "used_bytes": None,
                        "free_bytes": None,
                        "total_bytes": None,
                        "name": item.get("name") or mount,
                    }
                d = disks_map[mount]
                if key.startswith("vfs.fs.pused["):
                    d["used_pct"] = round(max(0.0, min(100.0, val)), 1)
                    disk_space_chart_items[mount] = {"item": item, "mode": "used_pct"}
                elif key.startswith("vfs.fs.total["):
                    d["total_bytes"] = max(0.0, val)
                elif key.startswith("vfs.fs.used["):
                    d["used_bytes"] = max(0.0, val)
            elif key.startswith("vfs.dev.") and val is not None:
                dev = _extract_mount(key)
                dio = _get_disk_io(dev)
                if key.startswith("vfs.dev.util["):
                    dio["util_pct"] = round(max(0.0, min(100.0, val)), 1)
                    disk_io_chart_items[dev] = (item, False)
                elif key.startswith("vfs.dev.queue_size["):
                    dio["queue"] = round(val, 2)
                elif key.startswith("vfs.dev.read.rate["):
                    # read.rate can be ops/s; still display if bytes not present
                    if dio["read_bps"] is None:
                        dio["read_bps"] = round(val, 1)
                elif key.startswith("vfs.dev.write.rate["):
                    if dio["write_bps"] is None:
                        dio["write_bps"] = round(val, 1)
                elif key.startswith("vfs.dev.read.await["):
                    dio["read_await_ms"] = round(max(0.0, val), 2)
                elif key.startswith("vfs.dev.write.await["):
                    dio["write_await_ms"] = round(max(0.0, val), 2)
            elif ("\\PhysicalDisk(" in key or "\\LogicalDisk(" in key) and val is not None:
                m_dev = re.search(r"\\(?:Physical|Logical)Disk\(([^)]+)\)\\([^\",]+)", key)
                if m_dev:
                    dev = m_dev.group(1).strip()
                    counter = m_dev.group(2).strip().lower()
                    dio = _get_disk_io(dev)
                    if "% disk time" in counter:
                        dio["util_pct"] = round(max(0.0, min(100.0, val)), 1)
                        disk_io_chart_items[dev] = (item, False)
                    elif "% idle time" in counter and dio["util_pct"] is None:
                        # Zabbix Windows template preprocesses "% Idle Time" into
                        # "Disk utilization by idle time" (already 0..100% utilization).
                        item_name_l = (item.get("name") or "").lower()
                        already_util = "utilization" in item_name_l
                        util_val = val if already_util else (100.0 - val)
                        dio["util_pct"] = round(max(0.0, min(100.0, util_val)), 1)
                        disk_io_chart_items[dev] = (item, not already_util)
                    elif "disk read bytes/sec" in counter:
                        dio["read_bps"] = round(max(0.0, val), 1)
                    elif "disk write bytes/sec" in counter:
                        dio["write_bps"] = round(max(0.0, val), 1)
                    elif "disk reads/sec" in counter:
                        dio["read_iops"] = round(max(0.0, val), 2)
                    elif "disk writes/sec" in counter:
                        dio["write_iops"] = round(max(0.0, val), 2)
                    elif "avg. disk sec/read" in counter:
                        dio["read_await_ms"] = round(max(0.0, val * 1000.0), 2)
                    elif "avg. disk sec/write" in counter:
                        dio["write_await_ms"] = round(max(0.0, val * 1000.0), 2)
                    elif "current disk queue length" in counter:
                        dio["queue"] = round(max(0.0, val), 2)
            elif key.startswith("net.if.in[") or key.startswith("net.if.out["):
                if val is not None:
                    raw_if = _extract_mount(key)
                    if re.match(r"^if(?:HC)?(?:In|Out)Octets\.", raw_if):
                        idx = raw_if.split(".", 1)[1]
                        iname = item.get("name") or ""
                        if ":" in iname:
                            if_name = iname.split(":", 1)[0].strip()
                        else:
                            if_name = f"if{idx}"
                    else:
                        if_name = raw_if
                    if if_name not in net_map:
                        net_map[if_name] = {"name": if_name, "in_bps": None, "out_bps": None, "units": item.get("units") or "bps"}
                    if if_name not in net_chart_items:
                        net_chart_items[if_name] = {"in": None, "out": None}
                    if key.startswith("net.if.in["):
                        net_map[if_name]["in_bps"] = round(val, 1)
                        if net_chart_items[if_name]["in"] is None or ",bytes]" not in key:
                            net_chart_items[if_name]["in"] = item
                    else:
                        net_map[if_name]["out_bps"] = round(val, 1)
                        if net_chart_items[if_name]["out"] is None or ",bytes]" not in key:
                            net_chart_items[if_name]["out"] = item
            elif key.startswith("service.info[") and ",state]" in key and val is not None:
                svc_name = _extract_mount(key)
                # Windows service.info state: 0=Running, 6=Stopped, 7=Unknown, etc.
                state_code = int(val)
                services_list.append({
                    "name": item.get("name") or svc_name,
                    "key": svc_name,
                    "running": state_code == 0,
                    "state_code": state_code,
                    "state_label": _WIN_SERVICE_STATES.get(state_code, f"State {state_code}"),
                })
            elif key.startswith("systemd.unit.info[") and val is not None:
                svc_name = _extract_mount(key)
                state_code = int(val)
                services_list.append({
                    "name": item.get("name") or svc_name,
                    "key": svc_name,
                    "running": state_code == 1,
                    "state_code": state_code,
                    "state_label": "Active" if state_code == 1 else "Inactive",
                })

            # Collect a compact list of key numeric items (for "other metrics" table)
            if val is not None and not key.startswith("vfs.fs.") and not key.startswith("net.if.") and len(all_numeric_metrics) < 30:
                if any(p in key for p in ("system.cpu.", "vm.memory.", "system.swap.", "proc.num", "kernel.", "system.users.")) or "processor queue" in key.lower():
                    all_numeric_metrics.append({
                        "name": item.get("name") or key,
                        "key": key,
                        "value": round(val, 2),
                        "units": item.get("units") or "",
                    })

        # Fill computed RAM & swap bytes
        if summary["ram_used_bytes"] is None and summary["ram_total_bytes"] and summary["ram_available_bytes"] is not None:
            summary["ram_used_bytes"] = max(0.0, summary["ram_total_bytes"] - summary["ram_available_bytes"])
        if summary["swap_used_bytes"] is None and summary["swap_total_bytes"] and summary["swap_free_bytes"] is not None:
            summary["swap_used_bytes"] = max(0.0, summary["swap_total_bytes"] - summary["swap_free_bytes"])
        if summary["swap_pct"] is None and summary["swap_total_bytes"] and summary["swap_used_bytes"] is not None:
            summary["swap_pct"] = round(max(0.0, min(100.0, (summary["swap_used_bytes"] / summary["swap_total_bytes"]) * 100.0)), 1)

        # Fill computed disk free/used/pct values symmetrically
        disks: List[Dict[str, Any]] = []
        for d in disks_map.values():
            if d["free_bytes"] is None and d["total_bytes"] is not None:
                if d["used_bytes"] is not None:
                    d["free_bytes"] = max(0.0, d["total_bytes"] - d["used_bytes"])
                elif d["used_pct"] is not None:
                    d["free_bytes"] = max(0.0, d["total_bytes"] * (1.0 - d["used_pct"] / 100.0))
            if d["used_bytes"] is None and d["total_bytes"] is not None and d["free_bytes"] is not None:
                d["used_bytes"] = max(0.0, d["total_bytes"] - d["free_bytes"])
            if d["used_pct"] is None and d["total_bytes"] and d["used_bytes"] is not None:
                d["used_pct"] = round(max(0.0, min(100.0, (d["used_bytes"] / d["total_bytes"]) * 100.0)), 1)
            disks.append(d)
        disks.sort(key=lambda x: x["used_pct"] if x["used_pct"] is not None else -1.0, reverse=True)

        # Sort disk I/O devices (put non-_Total first, busiest at top)
        disk_io_list = sorted(
            disk_io_map.values(),
            key=lambda x: (1 if x["device"] == "_Total" else 0, -(x["util_pct"] if x["util_pct"] is not None else -1.0), x["device"]),
        )
        util_vals = [d["util_pct"] for d in disk_io_list if d["util_pct"] is not None]
        if util_vals:
            summary["disk_io_pct"] = max(util_vals)

        # Fetch time-series history for charts
        time_from = int(time.time()) - hours * 3600
        charts: Dict[str, Any] = {
            "cpu": [],
            "ram": [],
            "load": [],
            "disk_io": [],
            "disk_io_label": "",
            "disk_io_by_device": [],
            "disk_space_by_mount": [],
            "network_by_iface": [],
        }

        if cpu_item:
            charts["cpu"] = await self._fetch_history_series(cpu_item, time_from)
        elif cpu_idle_item:
            idle_pts = await self._fetch_history_series(cpu_idle_item, time_from)
            charts["cpu"] = [{"t": p["t"], "v": round(max(0.0, min(100.0, 100.0 - p["v"])), 1)} for p in idle_pts]

        if ram_util_item:
            charts["ram"] = await self._fetch_history_series(ram_util_item, time_from)
        elif ram_pavail_item:
            pavail_pts = await self._fetch_history_series(ram_pavail_item, time_from)
            charts["ram"] = [{"t": p["t"], "v": round(max(0.0, min(100.0, 100.0 - p["v"])), 1)} for p in pavail_pts]

        if load_1_item:
            charts["load"] = await self._fetch_history_series(load_1_item, time_from)

        # Fetch separate history series for each disk (skip _Total if individual disks exist)
        dev_keys = sorted(disk_io_chart_items.keys())
        if len(dev_keys) > 1 and "_Total" in dev_keys:
            dev_keys = [k for k in dev_keys if k != "_Total"]
        for dev in dev_keys:
            d_item, invert = disk_io_chart_items[dev]
            dio_pts = await self._fetch_history_series(d_item, time_from)
            if invert:
                pts = [{"t": p["t"], "v": round(max(0.0, min(100.0, 100.0 - p["v"])), 1)} for p in dio_pts]
            else:
                pts = [{"t": p["t"], "v": round(max(0.0, min(100.0, p["v"])), 1)} for p in dio_pts]
            charts["disk_io_by_device"].append({"device": dev, "points": pts})
        if charts["disk_io_by_device"]:
            charts["disk_io"] = charts["disk_io_by_device"][0]["points"]
            charts["disk_io_label"] = charts["disk_io_by_device"][0]["device"]

        # Fetch separate space utilization (%) history + linear fill forecast for each mount point
        for d_info in disks:
            mount = d_info["mount"]
            cfg = disk_space_chart_items.get(mount)
            if not cfg:
                d_info["forecast"] = None
                continue
            sp_pts = await self._fetch_history_series(cfg["item"], time_from)
            if cfg["mode"] == "pfree":
                pts = [{"t": p["t"], "v": round(max(0.0, min(100.0, 100.0 - p["v"])), 1)} for p in sp_pts]
            else:
                pts = [{"t": p["t"], "v": round(max(0.0, min(100.0, p["v"])), 1)} for p in sp_pts]
            charts["disk_space_by_mount"].append({"mount": mount, "points": pts})
            d_info["forecast"] = _forecast_disk_full(pts, d_info.get("used_pct"))

        # Fetch network In/Out history (up to 4 busiest interfaces)
        top_ifaces = sorted(
            net_map.values(),
            key=lambda x: (x["in_bps"] or 0.0) + (x["out_bps"] or 0.0),
            reverse=True,
        )[:4]
        for ifc in top_ifaces:
            iname = ifc["name"]
            citems = net_chart_items.get(iname) or {}
            in_pts = await self._fetch_history_series(citems["in"], time_from) if citems.get("in") else []
            out_pts = await self._fetch_history_series(citems["out"], time_from) if citems.get("out") else []
            if in_pts or out_pts:
                charts["network_by_iface"].append({
                    "name": iname,
                    "in_points": in_pts,
                    "out_points": out_pts,
                })

        # Sort services: stopped/problem ones first
        services_list.sort(key=lambda s: (0 if not s["running"] else 1, s["name"].lower()))

        # Fetch recent problem/recovery events for this host
        recent_events: List[Dict[str, Any]] = []
        try:
            raw_events = await self.call(
                "event.get",
                {
                    "output": ["eventid", "name", "severity", "clock", "value"],
                    "hostids": [str(hostid)],
                    "source": 0,
                    "object": 0,
                    "sortfield": ["clock", "eventid"],
                    "sortorder": "DESC",
                    "limit": 12,
                },
            ) or []
            for ev in raw_events:
                recent_events.append({
                    "eventid": str(ev.get("eventid", "")),
                    "name": ev.get("name") or "",
                    "severity": int(ev.get("severity", 0)),
                    "clock": int(ev.get("clock", 0)),
                    "status": "PROBLEM" if str(ev.get("value")) == "1" else "RESOLVED",
                })
        except ZabbixError:
            recent_events = []

        # Active triggers for this host
        raw_triggers = await self.call(
            "trigger.get",
            {
                "output": ["triggerid", "description", "priority", "lastchange", "comments"],
                "hostids": [str(hostid)],
                "filter": {"value": 1, "status": 0},
                "only_true": True,
                "skipDependent": True,
                "monitored": True,
                "sortfield": "priority",
                "sortorder": "DESC",
            },
        ) or []
        triggers = [
            {
                "triggerid": str(t["triggerid"]),
                "description": t.get("description", ""),
                "priority": int(t.get("priority", 0)),
                "lastchange": int(t.get("lastchange", 0)),
            }
            for t in raw_triggers
        ]

        avail_raw = str(primary.get("available") if primary.get("available") is not None else h.get("available", "0"))
        if avail_raw == "2" or summary["agent_ping"] == 0:
            avail_status = "down"
        elif avail_raw == "1" or summary["agent_ping"] == 1:
            avail_status = "up"
        else:
            avail_status = "unknown"

        return {
            "hostid": str(h["hostid"]),
            "name": h.get("name") or h.get("host", hostid),
            "host": h.get("host", ""),
            "ip": ip,
            "groups": [g.get("name", "") for g in (h.get("groups") or [])],
            "availability_status": avail_status,
            "error": primary.get("error") or h.get("error") or "",
            "hours": hours,
            "summary": summary,
            "disks": disks,
            "disk_io": disk_io_list,
            "interfaces": sorted(net_map.values(), key=lambda x: x["name"]),
            "services": services_list,
            "recent_events": recent_events,
            "metrics": all_numeric_metrics,
            "triggers": triggers,
            "charts": charts,
        }

    async def _fetch_history_series(
        self,
        item: Dict[str, Any],
        time_from: int,
        max_points: int = 120,
    ) -> List[Dict[str, Any]]:
        try:
            vtype = int(item.get("value_type", 0))
            if vtype not in (0, 3):
                vtype = 0
            rows = await self.call(
                "history.get",
                {
                    "output": ["clock", "value"],
                    "history": vtype,
                    "itemids": [str(item["itemid"])],
                    "time_from": time_from,
                    "sortfield": "clock",
                    "sortorder": "ASC",
                    "limit": 2000,
                },
            ) or []
        except ZabbixError:
            return []

        pts = []
        for r in rows:
            val = _safe_float(r.get("value"))
            if val is not None:
                pts.append({"t": int(r["clock"]), "v": round(val, 2)})

        if len(pts) > max_points:
            step = len(pts) / max_points
            pts = [pts[int(i * step)] for i in range(max_points - 1)] + [pts[-1]]
        return pts


_WIN_SERVICE_STATES = {
    0: "Running",
    1: "Paused",
    2: "Start pending",
    3: "Pause pending",
    4: "Continue pending",
    5: "Stop pending",
    6: "Stopped",
    7: "Unknown",
    255: "No such service",
}


def _forecast_disk_full(points: List[Dict[str, Any]], current_pct: Optional[float]) -> Optional[Dict[str, Any]]:
    """Simple linear regression ETA until disk reaches 100%."""
    if not points or len(points) < 6:
        return None
    t0 = points[0]["t"]
    xs = [(p["t"] - t0) / 3600.0 for p in points]  # hours
    ys = [float(p["v"]) for p in points]
    span_h = xs[-1] - xs[0]
    if span_h < 0.25:
        return None
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom  # pct per hour
    if slope > 0.05:
        cur = float(current_pct) if current_pct is not None else ys[-1]
        if cur >= 100.0:
            return {"status": "full", "rate_pct_h": round(slope, 2), "eta_hours": 0.0}
        eta_h = (100.0 - cur) / slope
        return {"status": "growing", "rate_pct_h": round(slope, 2), "eta_hours": round(eta_h, 1)}
    if slope < -0.05:
        return {"status": "freeing", "rate_pct_h": round(slope, 2), "eta_hours": None}
    return {"status": "stable", "rate_pct_h": round(slope, 2), "eta_hours": None}


def _detect_os_type(name: str, groups: List[str], uname: str) -> str:
    blob = " ".join([name, uname, *groups]).lower()
    if "mikrotik" in blob or "microtik" in blob or "routeros" in blob:
        return "router"
    if "qnap" in blob or "ts-" in blob or "nas" in blob or "synology" in blob:
        return "server"
    if "windows" in blob or "win32" in blob or "win64" in blob:
        return "windows"
    if "linux" in blob or "ubuntu" in blob or "debian" in blob or "centos" in blob or "proxmox" in blob or "pve" in blob:
        return "linux"
    return "server"


def _extract_snmp_mount(item_name: str, key: str) -> str:
    """Extract mount point from SNMP item name like '/share/MD0_DATA: Space utilization'."""
    if ":" in item_name:
        prefix = item_name.split(":", 1)[0].strip()
        if prefix:
            return prefix
    return _extract_mount(key)


def _extract_docker_name(key: str) -> str:
    """Extract container name from Zabbix key like docker.container_info.state.status["/collabora"]."""
    m = re.search(r'\["?/?([^"\]]+)"?\]', key or "")
    if m:
        return m.group(1).strip().lstrip("/")
    return ""


async def _fetch_docker_containers_impl(client: "ZabbixClient") -> Dict[str, Any]:
    items = await client.call(
        "item.get",
        {
            "output": ["hostid", "key_", "name", "lastvalue", "units", "lastclock"],
            "search": {"key_": "docker."},
            "filter": {"status": "0", "state": "0"},
        },
    ) or []

    # Collect hosts that have any docker.container_* items
    docker_host_ids = sorted({
        str(it["hostid"]) for it in items
        if it.get("hostid") and (it.get("key_") or "").startswith("docker.container_")
    })
    hosts_meta: Dict[str, Dict[str, Any]] = {}
    if docker_host_ids:
        raw_hosts = await client.call(
            "host.get",
            {
                "output": ["hostid", "host", "name"],
                "hostids": docker_host_ids,
                "selectInterfaces": ["ip", "dns", "main"],
            },
        ) or []
        for h in raw_hosts:
            hid = str(h["hostid"])
            ifaces = h.get("interfaces") or []
            primary = next((i for i in ifaces if str(i.get("main")) == "1"), ifaces[0] if ifaces else {})
            hosts_meta[hid] = {
                "hostid": hid,
                "name": h.get("name") or h.get("host", hid),
                "ip": primary.get("ip") or primary.get("dns") or "",
                "server_version": "",
                "os": "",
                "driver": "",
                "containers_size": None,
                "volumes_size": None,
                "images_size": 0.0,
                "goroutines": None,
                "nfd": None,
            }

    now = int(time.time())
    cmap: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _get(hid: str, cname: str) -> Dict[str, Any]:
        k = (hid, cname)
        if k not in cmap:
            hm = hosts_meta.get(hid, {"hostid": hid, "name": hid, "ip": ""})
            cmap[k] = {
                "hostid": hid,
                "host_name": hm["name"],
                "host_ip": hm["ip"],
                "name": cname,
                "image": "",
                "status": "unknown",
                "running": None,
                "restarting": False,
                "paused": False,
                "dead": False,
                "oom_killed": False,
                "exit_code": None,
                "error": "",
                "restart_count": 0,
                "pid": None,
                "created_at": None,
                "started_at": None,
                "finished_at": None,
                "uptime_sec": None,
                "cpu_pct": None,
                "online_cpus": None,
                "memory_bytes": None,
                "mem_max_bytes": None,
                "net_rx_bps": None,
                "net_tx_bps": None,
                "net_rx_pps": None,
                "net_tx_pps": None,
                "net_rx_errors": None,
                "net_tx_errors": None,
                "lastclock": 0,
            }
        return cmap[k]

    for it in items:
        hid = str(it.get("hostid") or "")
        if hid not in hosts_meta:
            continue
        key = it.get("key_") or ""
        raw_val = it.get("lastvalue")
        val = _safe_float(raw_val)
        hm = hosts_meta[hid]

        # Host-level Docker daemon metrics
        if key == "docker.server_version" and raw_val:
            hm["server_version"] = str(raw_val).strip()
            continue
        if key == "docker.operating_system" and raw_val:
            hm["os"] = str(raw_val).strip()
            continue
        if key == "docker.driver" and raw_val:
            hm["driver"] = str(raw_val).strip()
            continue
        if key == "docker.containers_size" and val is not None:
            hm["containers_size"] = max(0.0, val)
            continue
        if key == "docker.volumes_size" and val is not None:
            hm["volumes_size"] = max(0.0, val)
            continue
        if key.startswith("docker.image.size[") and val is not None:
            hm["images_size"] += max(0.0, val)
            continue
        if key == "docker.goroutines" and val is not None:
            hm["goroutines"] = int(val)
            continue
        if key == "docker.nfd" and val is not None:
            hm["nfd"] = int(val)
            continue

        if not (key.startswith("docker.container_") or key.startswith("docker.networks.")):
            continue
        cname = _extract_docker_name(key)
        if not cname:
            continue
        c = _get(hid, cname)
        lc = int(it.get("lastclock") or 0)
        if lc > c["lastclock"]:
            c["lastclock"] = lc

        if key.startswith("docker.container_info.image["):
            c["image"] = str(raw_val or "").strip()
        elif key.startswith("docker.container_info.state.status["):
            if raw_val:
                c["status"] = str(raw_val).strip().lower()
        elif key.startswith("docker.container_info.state.running["):
            if val is not None:
                c["running"] = int(val) == 1
        elif key.startswith("docker.container_info.state.restarting["):
            if val is not None:
                c["restarting"] = int(val) == 1
        elif key.startswith("docker.container_info.state.paused["):
            if val is not None:
                c["paused"] = int(val) == 1
        elif key.startswith("docker.container_info.state.dead["):
            if val is not None:
                c["dead"] = int(val) == 1
        elif key.startswith("docker.container_info.state.oomkilled["):
            if val is not None:
                c["oom_killed"] = int(val) == 1
        elif key.startswith("docker.container_info.state.exitcode["):
            if val is not None:
                c["exit_code"] = int(val)
        elif key.startswith("docker.container_info.state.pid["):
            if val is not None and val > 0:
                c["pid"] = int(val)
        elif key.startswith("docker.container_info.state.error["):
            c["error"] = str(raw_val or "").strip()
        elif key.startswith("docker.container_info.restart_count["):
            if val is not None:
                c["restart_count"] = int(val)
        elif key.startswith("docker.container_info.created["):
            if val is not None and val > 946684800:
                c["created_at"] = int(val)
        elif key.startswith("docker.container_info.started["):
            if val is not None and val > 946684800:
                c["started_at"] = int(val)
        elif key.startswith("docker.container_info.finished["):
            if val is not None and val > 946684800:
                c["finished_at"] = int(val)
        elif key.startswith("docker.container_stats.cpu_pct_usage["):
            if val is not None:
                c["cpu_pct"] = round(max(0.0, val), 2)
        elif key.startswith("docker.container_stats.online_cpus["):
            if val is not None:
                c["online_cpus"] = int(val)
        elif key.startswith("docker.container_stats.memory.usage["):
            if val is not None:
                c["memory_bytes"] = max(0.0, val)
        elif key.startswith("docker.container_stats.memory.max_usage["):
            if val is not None and val > 0:
                c["mem_max_bytes"] = max(0.0, val)
        elif key.startswith("docker.networks.rx_bytes["):
            if val is not None:
                c["net_rx_bps"] = max(0.0, val)
        elif key.startswith("docker.networks.tx_bytes["):
            if val is not None:
                c["net_tx_bps"] = max(0.0, val)
        elif key.startswith("docker.networks.rx_packets["):
            if val is not None:
                c["net_rx_pps"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.tx_packets["):
            if val is not None:
                c["net_tx_pps"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.rx_errors["):
            if val is not None:
                c["net_rx_errors"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.tx_errors["):
            if val is not None:
                c["net_tx_errors"] = round(max(0.0, val), 2)

    containers = []
    for c in cmap.values():
        if c["status"] == "unknown" and c["running"] is not None:
            c["status"] = "running" if c["running"] else "exited"
        if c["running"] is None:
            c["running"] = c["status"] == "running"
        if c["running"] and c["started_at"]:
            c["uptime_sec"] = max(0, now - c["started_at"])
        containers.append(c)

    def _sort_key(x: Dict[str, Any]) -> Tuple[int, str, str]:
        if x["oom_killed"] or x["dead"]:
            rank = 0
        elif x["restarting"]:
            rank = 1
        elif not x["running"]:
            rank = 2
        elif x["paused"]:
            rank = 3
        else:
            rank = 4
        return (rank, x["host_name"].lower(), x["name"].lower())

    containers.sort(key=_sort_key)

    total = len(containers)
    running = sum(1 for c in containers if c["running"] and not c["paused"] and not c["restarting"])
    stopped = sum(1 for c in containers if not c["running"])
    restarting = sum(1 for c in containers if c["restarting"] or c["restart_count"] > 0)
    oom = sum(1 for c in containers if c["oom_killed"])

    return {
        "updated_at": now,
        "summary": {
            "total": total,
            "running": running,
            "stopped": stopped,
            "restarting": restarting,
            "oom_killed": oom,
            "hosts_count": len(hosts_meta),
        },
        "hosts": sorted(hosts_meta.values(), key=lambda x: x["name"].lower()),
        "containers": containers,
    }


async def _fetch_docker_container_details_impl(
    client: "ZabbixClient",
    hostid: str,
    container_name: str,
    hours: int = 24,
) -> Dict[str, Any]:
    hours = max(1, min(int(hours or 24), 168))
    cname_clean = container_name.strip().lstrip("/")

    raw_hosts = await client.call(
        "host.get",
        {
            "output": ["hostid", "host", "name"],
            "hostids": [str(hostid)],
            "selectInterfaces": ["ip", "dns", "main"],
        },
    ) or []
    if not raw_hosts:
        raise ZabbixError(f"Хост {hostid} не найден")
    h = raw_hosts[0]
    ifaces = h.get("interfaces") or []
    primary = next((i for i in ifaces if str(i.get("main")) == "1"), ifaces[0] if ifaces else {})
    host_name = h.get("name") or h.get("host", str(hostid))
    host_ip = primary.get("ip") or primary.get("dns") or ""

    items = await client.call(
        "item.get",
        {
            "output": ["itemid", "key_", "name", "lastvalue", "units", "value_type", "lastclock"],
            "hostids": [str(hostid)],
            "search": {"key_": f'/{cname_clean}"'},
            "filter": {"status": "0", "state": "0"},
        },
    ) or []

    now = int(time.time())
    info: Dict[str, Any] = {
        "hostid": str(hostid),
        "host_name": host_name,
        "host_ip": host_ip,
        "name": cname_clean,
        "image": "",
        "status": "unknown",
        "running": None,
        "restarting": False,
        "paused": False,
        "dead": False,
        "oom_killed": False,
        "exit_code": None,
        "error": "",
        "restart_count": 0,
        "pid": None,
        "created_at": None,
        "started_at": None,
        "finished_at": None,
        "uptime_sec": None,
        "cpu_pct": None,
        "cpu_user_rate": None,
        "cpu_kernel_rate": None,
        "throttled_periods": None,
        "throttled_time": None,
        "online_cpus": None,
        "memory_bytes": None,
        "mem_max_bytes": None,
        "net_rx_bps": None,
        "net_tx_bps": None,
        "net_rx_pps": None,
        "net_tx_pps": None,
        "net_rx_errors": None,
        "net_tx_errors": None,
    }
    chart_items: Dict[str, Optional[Dict[str, Any]]] = {"cpu": None, "ram": None, "rx": None, "tx": None}

    for it in items:
        key = it.get("key_") or ""
        if _extract_docker_name(key) != cname_clean:
            continue
        raw_val = it.get("lastvalue")
        val = _safe_float(raw_val)

        if key.startswith("docker.container_info.image["):
            info["image"] = str(raw_val or "").strip()
        elif key.startswith("docker.container_info.state.status[") and raw_val:
            info["status"] = str(raw_val).strip().lower()
        elif key.startswith("docker.container_info.state.running[") and val is not None:
            info["running"] = int(val) == 1
        elif key.startswith("docker.container_info.state.restarting[") and val is not None:
            info["restarting"] = int(val) == 1
        elif key.startswith("docker.container_info.state.paused[") and val is not None:
            info["paused"] = int(val) == 1
        elif key.startswith("docker.container_info.state.dead[") and val is not None:
            info["dead"] = int(val) == 1
        elif key.startswith("docker.container_info.state.oomkilled[") and val is not None:
            info["oom_killed"] = int(val) == 1
        elif key.startswith("docker.container_info.state.exitcode[") and val is not None:
            info["exit_code"] = int(val)
        elif key.startswith("docker.container_info.state.pid[") and val is not None and val > 0:
            info["pid"] = int(val)
        elif key.startswith("docker.container_info.state.error["):
            info["error"] = str(raw_val or "").strip()
        elif key.startswith("docker.container_info.restart_count[") and val is not None:
            info["restart_count"] = int(val)
        elif key.startswith("docker.container_info.created[") and val is not None and val > 946684800:
            info["created_at"] = int(val)
        elif key.startswith("docker.container_info.started[") and val is not None and val > 946684800:
            info["started_at"] = int(val)
        elif key.startswith("docker.container_info.finished[") and val is not None and val > 946684800:
            info["finished_at"] = int(val)
        elif key.startswith("docker.container_stats.cpu_pct_usage["):
            chart_items["cpu"] = it
            if val is not None:
                info["cpu_pct"] = round(max(0.0, val), 2)
        elif key.startswith("docker.container_stats.cpu_usage.user.rate[") and val is not None:
            info["cpu_user_rate"] = round(max(0.0, val), 4)
        elif key.startswith("docker.container_stats.cpu_usage.kernel.rate[") and val is not None:
            info["cpu_kernel_rate"] = round(max(0.0, val), 4)
        elif key.startswith("docker.container_stats.cpu_usage.throttled_periods[") and val is not None:
            info["throttled_periods"] = int(val)
        elif key.startswith("docker.container_stats.cpu_usage.throttled_time[") and val is not None:
            info["throttled_time"] = round(max(0.0, val), 3)
        elif key.startswith("docker.container_stats.online_cpus[") and val is not None:
            info["online_cpus"] = int(val)
        elif key.startswith("docker.container_stats.memory.usage["):
            chart_items["ram"] = it
            if val is not None:
                info["memory_bytes"] = max(0.0, val)
        elif key.startswith("docker.container_stats.memory.max_usage[") and val is not None and val > 0:
            info["mem_max_bytes"] = max(0.0, val)
        elif key.startswith("docker.networks.rx_bytes["):
            chart_items["rx"] = it
            if val is not None:
                info["net_rx_bps"] = max(0.0, val)
        elif key.startswith("docker.networks.tx_bytes["):
            chart_items["tx"] = it
            if val is not None:
                info["net_tx_bps"] = max(0.0, val)
        elif key.startswith("docker.networks.rx_packets[") and val is not None:
            info["net_rx_pps"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.tx_packets[") and val is not None:
            info["net_tx_pps"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.rx_errors[") and val is not None:
            info["net_rx_errors"] = round(max(0.0, val), 2)
        elif key.startswith("docker.networks.tx_errors[") and val is not None:
            info["net_tx_errors"] = round(max(0.0, val), 2)

    if info["status"] == "unknown" and info["running"] is not None:
        info["status"] = "running" if info["running"] else "exited"
    if info["running"] is None:
        info["running"] = info["status"] == "running"
    if info["running"] and info["started_at"]:
        info["uptime_sec"] = max(0, now - info["started_at"])

    time_from = now - hours * 3600
    charts: Dict[str, Any] = {"cpu": [], "ram_mb": [], "net_rx": [], "net_tx": []}
    if chart_items["cpu"]:
        charts["cpu"] = await client._fetch_history_series(chart_items["cpu"], time_from)
    if chart_items["ram"]:
        raw_ram = await client._fetch_history_series(chart_items["ram"], time_from)
        charts["ram_mb"] = [{"t": p["t"], "v": round(p["v"] / (1024 ** 2), 1)} for p in raw_ram]
    if chart_items["rx"]:
        charts["net_rx"] = await client._fetch_history_series(chart_items["rx"], time_from)
    if chart_items["tx"]:
        charts["net_tx"] = await client._fetch_history_series(chart_items["tx"], time_from)

    return {"container": info, "charts": charts, "hours": hours}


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
