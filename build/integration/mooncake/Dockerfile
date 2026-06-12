FROM 3fs-distro-mi325x:latest

RUN apt update && apt install -y python3-pip && \
pip install -U pip && pip install numpy tqdm

#mooncake need to copy the hf3fs_usrbio.so to /usr/lib/
RUN cp /usr/local/lib/libhf3fs_api_shared.so /usr/lib/



RUN git clone https://github.com/kvcache-ai/Mooncake.git /opt/Mooncake
WORKDIR /opt/Mooncake

# as of 6/6/2026, the commit 579d283 does not compile with 3fs, use an earlier commit
RUN git checkout eed58e89
COPY patch /opt/Mooncake/mooncake-store/tests/

RUN bash dependencies.sh -y && \
cmake -S . -B build \
    -DUSE_3FS=ON \
    -DWITH_STORE=ON \
    -DWITH_TE=ON \
    -DWITH_STORE_RUST=OFF && \
cmake --build build -j && \
cmake --install build && \
pip install -e mooncake-wheel

RUN mkdir -p /opt/Mooncake/benchmark
COPY benchmark /opt/Mooncake/benchmark
RUN chmod +x /opt/Mooncake/benchmark/*


