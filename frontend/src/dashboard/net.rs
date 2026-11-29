//! Restrict the unauthenticated dashboard to connected IPv4 networks and literal local hosts.
use if_addrs::{IfAddr, get_if_addrs};
use std::net::{IpAddr, Ipv4Addr};
use tiny_http::{Method, Request};

/// A snapshot of eligible addresses and their connected network masks.
pub(super) struct Network {
    interfaces: Vec<(Ipv4Addr, Ipv4Addr)>,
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
        Ok(Self { interfaces, port })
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

    /// Check the TCP peer and literal Host, and require same-origin browser edits.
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
        local
            && connected
            && header("Sec-Fetch-Site") != Some("cross-site")
            && (request.method() != &Method::Post
                || header("Origin") == Some(&format!("http://{host}")))
    }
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
            port: 8765,
        };
        assert_eq!(network.url(), "http://192.168.1.2:8765");
    }
}
