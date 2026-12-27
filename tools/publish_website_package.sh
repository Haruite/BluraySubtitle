#!/usr/bin/env bash
set -euo pipefail

archive=$1
record="$archive.txt"
commit_record=${2:-}
archive_name=${archive##*/}
record_name=${record##*/}
if [[ "$commit_record" != --engine-index && ( ! -s "$archive" || ! -s "${commit_record:-$record}" ) ]]; then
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

engine_platform=
case "$archive_name" in
    BluraySubtitle_macos_x64.zip) engine_platform=macos-x64 ;;
    BluraySubtitle_freebsd_x64.tar.xz) engine_platform=freebsd-x64 ;;
esac

# Read the version index over authenticated SFTP. The compiler and the FreeBSD
# guest receive only the list of checksums, never the publishing credentials.
engine_dir="$remote_dir/LibreTranslate"
engine_index="$publish_temp/versions.txt"
engine_files=
if [[ -n "$engine_platform" ]]; then
    : > "$engine_index"
    if grep -Fxq LibreTranslate <<< "$remote_files"; then
        engine_files=$(printf '@cd "%s"\n@ls -1\n' "$engine_dir" |
            sftp "${sftp_options[@]}" "$destination" | tr -d '\r')
        if grep -Fxq "$engine_platform.txt" <<< "$engine_files"; then
            printf '@get "%s/%s.txt" "%s"\n' "$engine_dir" "$engine_platform" "$engine_index" |
                sftp "${sftp_options[@]}" "$destination"
        fi
    else
        printf '%s\n' "-mkdir \"$engine_dir\"" "cd \"$engine_dir\"" |
            sftp "${sftp_options[@]}" "$destination"
    fi
    # The previous URLs are embedded in released applications. Hard-link the
    # old files on the server, keeping those URLs without another upload.
    while IFS= read -r legacy; do
        [[ "$legacy" =~ ^LibreTranslate-([a-f0-9]{64})\.zip$ ]] || continue
        name="${BASH_REMATCH[1]}.zip"
        if ! grep -Fxq "$name" <<< "$engine_files"; then
            printf 'cd "%s"\n-ln "%s" "LibreTranslate/%s"\nls "LibreTranslate/%s"\n' "$remote_dir" "$legacy" "$name" "$name" |
                sftp "${sftp_options[@]}" "$destination"
            engine_files+=$'\n'"$name"
        fi
    done <<< "$remote_files"
fi
if [[ "$commit_record" == --engine-index ]]; then
    [[ -n "$engine_platform" ]] || exit 1
    mkdir -p build
    # Seed the first lookup from the verified 17ed509 releases. These are
    # receipts for existing files, independent of upstream version selection.
    if [[ ! -s "$engine_index" ]]; then
        case "$engine_platform" in
            macos-x64)
                version=2f2deb6ce87c21ac4e46282a45a8094eba0b22f328bb83160f3c0cdfbd8ae815
                checksum=5ee2bb95894677d0d6990e3e9c385eee0760147d7651ce1420ff30c29eda4047 ;;
            freebsd-x64)
                version=218abd3cd753e6218f594e494dee5acbfbb5dd6fd7ceca9f4dba8da81bfca7d8
                checksum=98c86b1f8b9f22e9e2a30be43cf84d849fb866f6d3ca4fa1e68ebaf44a7cc2ea ;;
        esac
        if grep -Fxq "$checksum.zip" <<< "$engine_files"; then
            printf '%s %s\n' "$version" "$checksum" > "$engine_index"
        fi
    fi
    cp "$engine_index" build/translation-index.txt
    exit 0
fi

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

if [[ -n "$engine_record" ]]; then
    engine="$archive.engine.zip"
    [[ -s "$engine" ]] || { echo "::error::Missing translation engine"; exit 1; }
    identity=$(python3 -c 'import json, sys; r = json.load(sys.stdin); print(r["version"], r["sha256"])' < "$engine_record")
    read -r version expected <<< "$identity"
    [[ "$version" =~ ^[a-f0-9]{64}$ && "$expected" =~ ^[a-f0-9]{64}$ ]] || exit 1
    if command -v sha256sum >/dev/null; then
        engine_digest=$(sha256sum -- "$engine")
    else
        engine_digest=$(shasum -a 256 -- "$engine")
    fi
    if [[ "$expected" != "${engine_digest%% *}" ]]; then
        echo "::error::Translation engine does not match the application package."
        exit 1
    fi
    engine_name="$expected.zip"
    published=$(awk -v key="$version" '$1 == key {print $2}' "$engine_index")
    if [[ -n "$published" && "$published" != "$expected" ]]; then
        echo "::error::A different translation archive is already published for this version."
        exit 1
    fi
    if ! grep -Fxq "$engine_name" <<< "$engine_files"; then
        {
            printf 'cd "%s"\n' "$engine_dir"
            printf 'put "%s" ".%s.part"\n' "$engine" "$engine_name"
            printf 'chmod 644 ".%s.part"\n' "$engine_name"
            printf 'rename ".%s.part" "%s"\n' "$engine_name" "$engine_name"
        } | sftp "${sftp_options[@]}" "$destination"
    fi
    if [[ -z "$published" ]]; then
        printf '%s %s\n' "$version" "$expected" >> "$engine_index"
        {
            printf 'cd "%s"\n' "$engine_dir"
            printf 'put "%s" ".%s.txt.part"\n' "$engine_index" "$engine_platform"
            printf 'chmod 644 ".%s.txt.part"\n' "$engine_platform"
            printf 'rename ".%s.txt.part" "%s.txt"\n' "$engine_platform" "$engine_platform"
        } | sftp "${sftp_options[@]}" "$destination"
    fi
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
