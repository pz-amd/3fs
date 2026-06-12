FROM open3fs/3fs-build:20250307-ubuntu2204 

#install Rust toolchain
ENV RUSTUP_PERMIT_COPY_RENAME=1
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"

#install FUSE
RUN wget -P /tmp https://github.com/libfuse/libfuse/releases/download/fuse-3.18.2/fuse-3.18.2.tar.gz  && \
    tar -zxvf /tmp/fuse-3.18.2.tar.gz -C /tmp && \
    cd /tmp/fuse-3.18.2 && \
    mkdir build && \
    cd build && \
    meson setup .. && \
    ninja && \
    ninja install && \
    rm -rf /tmp/fuse-3.18.2 && \
    ldconfig

#build FIO
RUN cd /root && git clone https://github.com/axboe/fio && \
    cd fio && ./configure && make && make install 

# a patch file for 3FS, fixes issues in benchmarks/storage_bench
COPY 3fs_patch/benchmarks/storage_bench/StorageBench.h.diff /tmp/StorageBench.h.diff

#build 3FS
RUN cd /root && git clone https://github.com/deepseek-ai/3FS.git &&  \
    cd /root/3FS/benchmarks/storage_bench && git apply /tmp/StorageBench.h.diff && \
    cd /root/3FS && git submodule update --init --recursive && ./patches/apply.sh && \
    cmake -S . -B build \
    -DCMAKE_CXX_COMPILER=clang++-14 -DCMAKE_C_COMPILER=clang-14 \
    -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
    -DSHUFFLE_METHOD=g++11 && \
    cmake --build build -j $(nproc) && \
    cd /root/3FS/benchmarks/fio_usrbio && \
    make HF3FS_INCLUDE_DIR=/root/3FS/src/lib/api HF3FS_LIB_DIR=/root/3FS/build/src/lib/api FIO_SRC_DIR=/root/fio && \
    cp /root/3FS/build/bin/* /usr/local/bin/ && \
    cp /root/3FS/src/lib/api/hf3fs_usrbio.h /usr/include/ && \
    cp /root/3FS/build/src/lib/api/libhf3fs_api_shared.so /usr/local/lib/ && \
    cp /root/3FS/benchmarks/fio_usrbio/hf3fs_usrbio.so /usr/local/lib/ && \
    ldconfig && \
    rm -rf /root/3FS 

RUN mkdir -p /opt/3fs/conf /opt/3fs/bin /opt/3fs/deploy /opt/3fs/logs /opt/3fs/client /opt/3fs/utils
COPY conf/* /opt/3fs/conf/
COPY bin/* /opt/3fs/bin/
COPY deploy /opt/3fs/deploy
COPY client /opt/3fs/client
COPY utils /opt/3fs/utils
RUN chmod +x /opt/3fs/bin/* /opt/3fs/client/*
ENV LD_LIBRARY_PATH=/opt/3fs/lib:$LD_LIBRARY_PATH 

WORKDIR /opt/3fs

ENTRYPOINT ["/bin/bash", "-c", "while true; do sleep 3600; done"]
