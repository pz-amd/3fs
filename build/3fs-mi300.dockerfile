FROM 3fs-base:latest

RUN apt update && apt install -y iproute2 net-tools iputils-ping telnet rdma-core libibumad-dev

COPY deps/libbnxt_re-231.0.162.0.tar.gz /tmp
     
RUN mv /usr/lib/x86_64-linux-gnu/libibverbs/libbnxt_re-rdmav34.so /usr/lib/x86_64-linux-gnu/libibverbs/libbnxt_re-rdmav34.so.inbox  && \
    tar -zxvf /tmp/libbnxt_re-231.0.162.0.tar.gz -C /tmp && \
    cd /tmp/libbnxt_re-231.0.162.0 && sh ./autogen.sh && ./configure && \
    make -C /tmp/libbnxt_re-231.0.162.0 clean all install && \
    rm -rf /tmp/libbnxt_re-231.0.162.0 && \
    echo '/usr/local/lib' > /etc/ld.so.conf.d/libbnxt_re.conf && \
    ldconfig


