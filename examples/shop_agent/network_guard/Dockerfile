ARG BASE_IMAGE=alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
FROM ${BASE_IMAGE}
RUN apk add --no-cache iptables
COPY guard.sh /guard.sh
RUN sed -i "s/\r$//" /guard.sh
ENTRYPOINT ["sh", "/guard.sh"]
