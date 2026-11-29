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
            .map(|i| i.0)
            .find(|ip| !ip.is_loopback())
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
