//! Restrict the unauthenticated dashboard to connected IPv4 networks and literal local hosts.
use if_addrs::{IfAddr, get_if_addrs};
use std::{
    fs,
    net::{IpAddr, Ipv4Addr},
    process::Command,
};
use tiny_http::{Method, Request};

/// A snapshot of eligible addresses and their connected network masks.
pub(super) struct Network {
    interfaces: Vec<(Ipv4Addr, Ipv4Addr)>,
    windows_host: Option<Ipv4Addr>,
    port: u16,
}

impl Network {
    /// Exclude public and unspecified interfaces from the dashboard.
    pub(super) fn discover(port: u16) -> std::io::Result<Self> {
        let interfaces = get_if_addrs()?
            .into_iter()
            .filter_map(|i| match i.addr {
                IfAddr::V4(a)
                    if a.ip.is_loopback() || a.ip.is_private() || a.ip.is_link_local() =>
                {
                    Some((a.ip, a.netmask))
                }
                _ => None,
            })
            .collect();
        Ok(Self {
            interfaces,
            windows_host: wsl_nat_host(),
            port,
        })
    }

    /// Prefer a LAN address for the link displayed in the terminal.
    pub(super) fn url(&self) -> String {
        let ip = self
            .interfaces
            .iter()
            .find(|(ip, mask)| !ip.is_loopback() && *mask != Ipv4Addr::BROADCAST)
            .map(|(ip, _)| *ip)
            .unwrap_or(Ipv4Addr::LOCALHOST);
        format!("http://{ip}:{}", self.port)
    }

    /// Recognize local readers, including Windows across its WSL NAT interface.
    pub(super) fn is_local_peer(&self, peer: IpAddr) -> bool {
        peer.is_loopback()
            || self.windows_host.map(IpAddr::from) == Some(peer)
            || self
                .interfaces
                .iter()
                .any(|(address, _)| peer == IpAddr::from(*address))
    }

    /// Check the TCP peer and literal Host, and keep API requests on the dashboard origin.
    pub(super) fn permits(&self, request: &Request) -> bool {
        let Some(IpAddr::V4(peer)) = request.remote_addr().map(|a| a.ip()) else {
            return false;
        };
        let header = |name: &'static str| {
            request
                .headers()
                .iter()
                .find(|h| h.field.equiv(name))
                .map(|h| h.value.as_str())
        };
        let host = header("Host").unwrap_or_default();
        let local = self
            .interfaces
            .iter()
            .any(|(ip, _)| host == format!("{ip}:{}", self.port));
        let connected = self.interfaces.iter().any(|(ip, mask)| {
            u32::from(*mask) != 0
                && u32::from(peer) & u32::from(*mask) == u32::from(*ip) & u32::from(*mask)
        });
        // The link from the LAN address to loopback is a browser navigation to the shell.
        let opens_dashboard = request.method() == &Method::Get
            && request.url() == "/"
            && header("Sec-Fetch-Mode") == Some("navigate")
            && header("Sec-Fetch-Dest") == Some("document");
        local
            && connected
            && (opens_dashboard || header("Sec-Fetch-Site") != Some("cross-site"))
            && (request.method() != &Method::Post
                || header("Origin") == Some(&format!("http://{host}")))
    }
}

/// Resolve the Windows host only when WSL confirms NAT networking.
fn wsl_nat_host() -> Option<Ipv4Addr> {
    let kernel = fs::read_to_string("/proc/sys/kernel/osrelease").ok()?;
    if !kernel.to_ascii_lowercase().contains("microsoft") {
        return None;
    }
    let mode = Command::new("wslinfo")
        .arg("--networking-mode")
        .output()
        .ok()?;
    if !mode.status.success() || mode.stdout.trim_ascii() != b"nat" {
        return None;
    }
    nat_gateway(&fs::read_to_string("/proc/net/route").ok()?)
}

/// Read the private default gateway of the WSL virtual Ethernet interface.
fn nat_gateway(routes: &str) -> Option<Ipv4Addr> {
    routes.lines().skip(1).find_map(|line| {
        let mut fields = line.split_whitespace();
        if fields.next()? != "eth0" || fields.next()? != "00000000" {
            return None;
        }
        // Linux's route table encodes IPv4 as a little-endian hexadecimal word.
        let gateway = u32::from_str_radix(fields.next()?, 16).ok()?;
        let flags = u32::from_str_radix(fields.next()?, 16).ok()?;
        let ip = Ipv4Addr::from(gateway.to_le_bytes());
        (flags & 0x3 == 0x3 && ip.is_private()).then_some(ip)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Given a private host-only address and an Ethernet subnet,
    /// When the terminal displays its dashboard address,
    /// Then it chooses the shared network's address.
    ///
    /// Source: docs/engineering/frontend-worker.md#local-web-dashboard
    #[test]
    fn shows_connected_subnet_address() {
        let network = Network {
            interfaces: vec![
                (Ipv4Addr::new(10, 255, 255, 254), Ipv4Addr::BROADCAST),
                (
                    Ipv4Addr::new(192, 168, 1, 2),
                    Ipv4Addr::new(255, 255, 255, 0),
                ),
            ],
            windows_host: None,
            port: 8765,
        };
        assert_eq!(network.url(), "http://192.168.1.2:8765");
    }

    /// Given the dashboard in a WSL NAT network with an eligible default gateway,
    /// When it classifies a reader of a protected request checkpoint,
    /// Then the Windows gateway, Linux host and loopback are local peers, while neighbors are denied.
    /// Source: docs/engineering/frontend-worker.md#local-web-dashboard
    #[test]
    fn protected_request_json_is_local_to_the_host() {
        let host = Ipv4Addr::new(172, 29, 20, 229);
        let windows = Ipv4Addr::new(172, 29, 16, 1);
        let routes = "Iface Destination Gateway Flags\n\
            tun0 00000000 0100000A 0003\n\
            eth0 00101DAC 00000000 0001\n\
            eth0 00000000 01101DAC 0003";
        let network = Network {
            interfaces: vec![(host, Ipv4Addr::new(255, 255, 240, 0))],
            windows_host: nat_gateway(routes),
            port: 8765,
        };
        assert_eq!(network.windows_host, Some(windows));
        assert!(network.is_local_peer(Ipv4Addr::LOCALHOST.into()));
        assert!(network.is_local_peer(host.into()));
        assert!(network.is_local_peer(windows.into()));
        assert!(!network.is_local_peer(Ipv4Addr::new(172, 29, 16, 2).into()));
        assert!(!network.is_local_peer(Ipv4Addr::new(10, 0, 0, 1).into()));
    }
}
