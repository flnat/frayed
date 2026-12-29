# Which of these answer? Prints each host:port among the arguments that accepts a TCP
# connection. "gateway" stands for the default gateway.
route=$(awk '$2 == "00000000" {print $3; exit}' /proc/net/route)
[ -n "$route" ] || exit 2
gateway=$(printf '%d.%d.%d.%d' "0x${route:6:2}" "0x${route:4:2}" "0x${route:2:2}" "0x${route:0:2}")
for target in "$@"; do
  host=${target%:*}
  [ "$host" = gateway ] && host=$gateway
  { timeout 5 bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$host" "${target##*:}" 2>/dev/null \
      && echo "$target"; } &
done
wait
