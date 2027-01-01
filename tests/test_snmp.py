"""SNMP BRIDGE-MIB parser: OID-suffix handling and table joins."""


def test_oid_suffix(tg):
    snmp = tg.snmp
    assert snmp._suffix(
        "1.3.6.1.2.1.17.4.3.1.2.0.17.34.51.68.85", snmp.OID_FDB_PORT
    ) == (0, 17, 34, 51, 68, 85)
    assert snmp._suffix("9.9.9", snmp.OID_FDB_PORT) is None


def test_mac_from_octets(tg):
    assert tg.snmp._mac_from_octets([1, 2, 3]) is None
    assert tg.snmp._mac_from_octets([0, 17, 34, 51, 68, 85]) == "00:11:22:33:44:55"


def test_parse_tables_joins_fdb_to_ifname(tg):
    snmp = tg.snmp
    result = snmp.parse_tables(
        sys_name="edge-switch",
        sys_descr="ExampleSwitch 24\nfirmware 1.2",
        device_id="snmp_192_0_2_12",
        device_ip="192.0.2.12",
        fdb={(0, 17, 34, 51, 68, 85): 5, (170, 187, 204, 0, 0, 1): 6},
        baseport_ifindex={5: 10, 6: 11},
        ifname={10: "GigabitEthernet5", 11: "GigabitEthernet6"},
        arp={"00:11:22:33:44:55": "192.0.2.50"},
        lldp={"GigabitEthernet5": "core-switch"},
    )

    assert result.device_name == "edge-switch"
    assert result.device_model == "ExampleSwitch 24"
    assert result.reachable is True

    hosts = {h.mac: h.port for h in result.hosts}
    assert hosts["00:11:22:33:44:55"] == "GigabitEthernet5"
    assert hosts["aa:bb:cc:00:00:01"] == "GigabitEthernet6"

    assert result.leases[0].ip == "192.0.2.50" and result.leases[0].hostname is None
    assert result.neighbors[0].local_port == "GigabitEthernet5"
    assert result.neighbors[0].remote_id == "core-switch"


def test_parse_tables_unknown_port_fallback(tg):
    result = tg.snmp.parse_tables(
        sys_name="sw", sys_descr=None, device_id="d", device_ip=None,
        fdb={(1, 2, 3, 4, 5, 6): 99}, baseport_ifindex={}, ifname={}, arp={}, lldp={},
    )
    assert result.hosts[0].port == "port99"
    assert result.device_model is None


def test_resolve_lldp_joins_port_names(tg):
    # lldpRemSysName keyed by (timeMark, localPortNum, index); lldpLocPortId by num.
    rem_by_port = {5: "core-sw", 7: "edge-sw"}
    loc_by_port = {5: "GigabitEthernet5"}  # port 7 has no local name
    resolved = tg.snmp.resolve_lldp(rem_by_port, loc_by_port)
    assert resolved == {"GigabitEthernet5": "core-sw", "port7": "edge-sw"}


def test_lldp_suffix_extractors(tg):
    snmp = tg.snmp
    rem = snmp._lldp_rem_by_port(
        {f"{snmp.OID_LLDP_REM_SYSNAME}.0.5.1": "core-sw"}
    )
    assert rem == {5: "core-sw"}
    loc = snmp._lldp_loc_by_port({f"{snmp.OID_LLDP_LOC_PORTID}.5": "Gi5"})
    assert loc == {5: "Gi5"}


def test_mau_types_are_joined_by_interface_not_mau_index(tg):
    s = tg.snmp
    names = {10:"A", 20:"B", 30:"C", 40:"D", 50:"E"}
    data = {s.OID_IF_MAU_TYPE + "." + key: s.OID_MAU_TYPES + "." + kind for key,kind in [
        ("10.1","30"), ("20.1","26"), ("30.1","71"), ("40.1","22"), ("50.1","26"), ("50.2","30"),
    ]}
    assert s._mau_media(data,names) == {"A":"copper","B":"fiber","C":"dac","E":"unknown"}
