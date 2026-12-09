#!/bin/sh

# Wait until the dashboard can serve requests through to the web API.
(
    attempts=0
    while [ "$attempts" -lt 120 ]; do
        if wget -q -T 2 -O /dev/null http://127.0.0.1/_simsom_ready 2>/dev/null; then
            printf '\n************************************************\nSimSoM NGen is ready!\nOpen http://127.0.0.1:5173 in your browser.\n************************************************\n\n'
            exit 0
        fi
        attempts=$((attempts + 1))
        sleep 1
    done
    echo 'SimSoM NGen is still starting. Check the messages above if it does not open.'
) &
