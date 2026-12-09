# PlatformIO extra script: retry the Teensy upload once.
# After teensy_reboot the first write often fails ("error writing to
# Teensy") while the bootloader is still busy; an immediate second attempt
# always succeeds.
Import("env")  # noqa: F821  (provided by PlatformIO)

if env.subst("$UPLOAD_PROTOCOL") == "teensy-cli":  # noqa: F821
    env.Replace(  # noqa: F821
        UPLOADCMD="$UPLOADER $UPLOADERFLAGS $SOURCES || $UPLOADER $UPLOADERFLAGS $SOURCES")
