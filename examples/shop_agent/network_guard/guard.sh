set -eu

iptables -P OUTPUT DROP
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT

for resolver in $(awk '$1 == "nameserver" && $2 !~ /:/ {print $2}' /etc/resolv.conf); do
    iptables -A OUTPUT -d "$resolver" -p udp --dport 53 -j ACCEPT
    iptables -A OUTPUT -d "$resolver" -p tcp --dport 53 -j ACCEPT
done

for range in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 172.16.0.0/12 \
    192.168.0.0/16 224.0.0.0/3; do
    iptables -A OUTPUT -d "$range" -j REJECT
done

iptables -A OUTPUT -p tcp --dport 443 -j ACCEPT

if [ -e /proc/net/if_inet6 ]; then
    ip6tables -P OUTPUT DROP
    ip6tables -A OUTPUT -o lo -j ACCEPT
fi

echo "guard ready"
trap 'exit 0' TERM INT
sleep infinity &
wait
