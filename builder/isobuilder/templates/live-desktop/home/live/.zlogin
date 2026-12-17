# Entorno live de @DISTRO_NAME@: al entrar en tty1, el escritorio con el instalador.
if [[ $(tty) == /dev/tty1 && ! -e /tmp/.isoinstall-launched ]]; then
    touch /tmp/.isoinstall-launched
    /usr/local/bin/isoinstall-session
    echo
    echo "Para volver al escritorio: isoinstall-session"
    echo "Solo el instalador, a pantalla completa: sudo isoinstall-launch"
fi
