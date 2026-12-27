#!/usr/bin/env bash
set -euo pipefail

archive=$1
record="$archive.txt"
commit_record=${2:-}
archive_name=${archive##*/}
record_name=${record##*/}
if [[ ! -s "$archive" || ! -s "${commit_record:-$record}" ]]; then
    echo "::error::Expected a non-empty archive and build record at $archive."
    exit 1
fi

: "${SFTP_HOST:?Missing SFTP_HOST secret}"
: "${SFTP_KNOWN_HOSTS:?Missing SFTP_KNOWN_HOSTS secret}"
: "${SFTP_PRIVATE_KEY:?Missing SFTP_PRIVATE_KEY secret}"

publish_temp=$(mktemp -d)
unset SSH_AGENT_PID SSH_AUTH_SOCK
trap '
    if [[ -n "${SSH_AGENT_PID:-}" ]]; then
        ssh-agent -k >/dev/null || true
    fi
    rm -rf -- "$publish_temp"
' EXIT

if command -v sha256sum >/dev/null; then
    digest=$(sha256sum -- "$archive")
else
    digest=$(shasum -a 256 -- "$archive")
fi
digest=${digest%% *}
if [[ -n "$commit_record" ]]; then
    record="$publish_temp/$record_name"
    {
        printf 'sha256=%s\n' "$digest"
        tr -d '\r' < "$commit_record"
    } > "$record"
fi
commit=$(tr -d '\r' < "$record" | sed -n 's/^commit=//p')
checksum=$(tr -d '\r' < "$record" | sed -n 's/^sha256=//p')
if [[ "$checksum" != "$digest" || "$commit" != "$GITHUB_SHA" ]]; then
    echo "::error::The archive or build record does not match the current commit."
    exit 1
fi

# Keep each native runner's exact input versions next to its digest. The source
# builder needs only these small records, not eight large binary downloads.
engine_record=
if [[ "$archive_name" != BluraySubtitle_sources.tar.xz ]]; then
    index="$publish_temp/source-index.json"
    case "$archive_name" in
        *.7z) "$(cygpath -u "$BUILD_SEVEN_ZIP")" x -so "$archive" \
            "${archive_name%.7z}/_internal/legal/source-index.json" > "$index" ;;
        *.zip)
            if [[ "$archive_name" == BluraySubtitle_macos_x64.zip ]]; then
                engine_record="$publish_temp/translation-native.json"
                unzip -p "$archive" 'BluraySubtitle.app/Contents/Resources/Runtime/translation-native.json' > "$engine_record"
            fi
            unzip -p "$archive" 'BluraySubtitle.app/Contents/Resources/Runtime/legal/source-index.json' > "$index" ;;
        BluraySubtitle_freebsd_x64.tar.xz)
            tar -xJf "$archive" -C "$publish_temp" BluraySubtitle/_internal/{legal/source-index.json,translation-native.json}
            index="$publish_temp/BluraySubtitle/_internal/legal/source-index.json"
            engine_record="$publish_temp/BluraySubtitle/_internal/translation-native.json" ;;
        *.tar.xz) tar -xJOf "$archive" BluraySubtitle/_internal/legal/source-index.json > "$index" ;;
        *) echo "::error::Unsupported archive $archive_name"; exit 1 ;;
    esac
    [[ -s "$index" ]] || { echo "::error::Missing source index"; exit 1; }
    upload_record="$publish_temp/with-sources.txt"
    {
        tr -d '\r' < "$record" | sed '/^sources=/d'
        printf 'sources='
        gzip -cn "$index" | base64 | tr -d '\r\n'
        printf '\n'
    } > "$upload_record"
    [[ $(wc -c < "$upload_record") -lt 65536 ]] || { echo "::error::Source index too large"; exit 1; }
    record="$upload_record"
fi

engine_name=
if [[ -n "$engine_record" ]]; then
    engine="$archive.engine.zip"
    [[ -s "$engine" ]] || { echo "::error::Missing translation engine"; exit 1; }
    expected=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["sha256"])' < "$engine_record")
    if command -v sha256sum >/dev/null; then
        engine_digest=$(sha256sum -- "$engine")
    else
        engine_digest=$(shasum -a 256 -- "$engine")
    fi
    if [[ "$expected" != "${engine_digest%% *}" ]]; then
        echo "::error::Translation engine does not match the application package."
        exit 1
    fi
    engine_name="LibreTranslate-$expected.zip"
fi

agent_environment=$(ssh-agent -a "$publish_temp/agent" -s)
eval "$agent_environment" >/dev/null
printf '%s\n' "$SFTP_PRIVATE_KEY" | tr -d '\r' | ssh-add -
unset SFTP_PRIVATE_KEY
printf '%s\n' "$SFTP_KNOWN_HOSTS" > "$publish_temp/known_hosts"

remote_dir=${SFTP_REMOTE_DIR:-/usr/share/nginx/html/tools/BluraySubtitle}
destination="${SFTP_USER:-bluray-deploy}@$SFTP_HOST"
sftp_options=(
    -b - -P "${SFTP_PORT:-22}"
    -o StrictHostKeyChecking=yes
    -o "UserKnownHostsFile=\"$publish_temp/known_hosts\""
)
remote_files=$(printf '@cd "%s"\n@ls -1\n' "$remote_dir" |
    sftp "${sftp_options[@]}" "$destination" | tr -d '\r')

# Some targets build native translation libraries for which PyPI has no wheels.
# The app records their digest, so older releases can still fetch their exact archive.
if [[ -n "$engine_name" ]] && ! grep -Fxq "$engine_name" <<< "$remote_files"; then
    {
        printf 'cd "%s"\n' "$remote_dir"
        printf 'put "%s" ".%s.part"\n' "$engine" "$engine_name"
        printf 'chmod 644 ".%s.part"\n' "$engine_name"
        printf 'rename ".%s.part" "%s"\n' "$engine_name" "$engine_name"
    } | sftp "${sftp_options[@]}" "$destination"
fi

staged_archive=".$archive_name.part"
staged_record=".$record_name.part"
{
    printf 'cd "%s"\n' "$remote_dir"
    printf 'put "%s" "%s"\n' "$archive" "$staged_archive"
    printf 'put "%s" "%s"\n' "$record" "$staged_record"
    printf 'chmod 644 "%s"\n' "$staged_archive" "$staged_record"
    # Remove the previous record before replacing its archive.
    if grep -Fxq "$record_name" <<< "$remote_files"; then
        printf 'rm "%s"\n' "$record_name"
    fi
    printf 'rename "%s" "%s"\n' "$staged_archive" "$archive_name"
    printf 'rename "%s" "%s"\n' "$staged_record" "$record_name"
} | sftp "${sftp_options[@]}" "$destination"
