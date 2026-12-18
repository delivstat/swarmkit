# simple-kb for the dots stack: each chat's attached files go to a base of their own
# (design/details/dots-files.md). SKB_EXTRAS picks what it can read:
#   serve                        Markdown, text, HTML
#   serve,formats                + PDFs (fdoc, installed as an engine) and Office files (Docling)
#   serve,formats,ocr,media      + scans and images, recordings and videos (the default)
# None of them need PyTorch: simple-kb reads Office files with docling-slim, and recordings with
# sherpa-onnx.
FROM python:3.12-slim

ARG SKB_VERSION=">=0.6.0,<0.7"
ARG SKB_EXTRAS="serve,formats,ocr,media"

# ffmpeg reads recordings and videos (`media`).
RUN case ",${SKB_EXTRAS}," in *,media,*) \
      apt-get update && apt-get install -y --no-install-recommends ffmpeg \
      && rm -rf /var/lib/apt/lists/* ;; \
    esac
RUN pip install --no-cache-dir "simple-kb[${SKB_EXTRAS}]${SKB_VERSION}"

COPY skb/start.sh /usr/local/bin/skb-start
RUN chmod 0755 /usr/local/bin/skb-start \
 && useradd --create-home --uid 10001 skb \
 && mkdir -p /data /skb-token \
 && chown skb:skb /data /skb-token

USER skb
ENV SKB_HOME=/data
EXPOSE 8765
ENTRYPOINT ["skb-start"]
