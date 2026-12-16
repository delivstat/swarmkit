FROM debian:bookworm-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      xvfb openbox xdotool imagemagick mousepad dbus-x11 at-spi2-core python3-pyatspi \
      fonts-dejavu-core adwaita-icon-theme-full ca-certificates procps \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -s /bin/bash user
COPY start.sh elements.py /opt/desk/
RUN chmod +x /opt/desk/start.sh
USER user
WORKDIR /home/user
ENV DISPLAY=:1 GTK_A11Y=atspi NO_AT_BRIDGE=0
CMD ["/opt/desk/start.sh"]
