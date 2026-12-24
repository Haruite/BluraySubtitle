-- Prefer PotPlayer bookmarks, then FFmetadata, for the current playlist entry.
local mp = require('mp')
local utils = require('mp.utils')
local pending

local function open_sidecar(path)
    local info = utils.file_info(path)
    if info and info.is_file then return io.open(path, 'rb') end
end

-- LuaJIT has no standard utf8 library.
local function utf8_char(n)
    local char, floor = string.char, math.floor
    if n < 0x80 then return char(n) end
    local last = 0x80 + n % 64
    if n < 0x800 then return char(0xc0 + floor(n / 64), last) end
    local middle = 0x80 + floor(n / 64) % 64
    if n < 0x10000 then return char(0xe0 + floor(n / 4096), middle, last) end
    return char(0xf0 + floor(n / 262144), 0x80 + floor(n / 4096) % 64, middle, last)
end

local function wide_line(file)
    -- Read aligned UTF-16LE units: a newline byte can also occur inside a title.
    local text, high, in_title = {}, nil, false
    while true do
        local unit = file:read(2)
        if not unit then
            if #text == 0 then return nil end
            break
        end
        if #unit ~= 2 then return nil end
        local n = unit:byte(1) + unit:byte(2) * 256
        if n == 10 then break end
        if n == 42 then
            if in_title then
                -- The optional thumbnail is ASCII hex stored as wide characters.
                -- Lua's line reader cannot reliably skip embedded NULs.
                while true do
                    local block = file:read(8192)
                    if not block then break end
                    local _, last = block:find('\n\0', 1, true)
                    if last then
                        file:seek('cur', last - #block)
                        break
                    end
                end
                break
            end
            in_title = true
        end
        if high then
            if n < 0xdc00 or n > 0xdfff then return nil end
            n = 0x10000 + (high - 0xd800) * 1024 + n - 0xdc00
            high = nil
        end
        if n >= 0xd800 and n <= 0xdbff then
            high = n
        elseif n >= 0xdc00 and n <= 0xdfff then
            return nil
        else
            text[#text + 1] = utf8_char(n)
        end
    end
    return table.concat(text)
end

local function read_bookmarks(file)
    local prefix = file:read(2)
    local wide = prefix == '\255\254' or prefix == '[\0'
    if not wide and prefix ~= '[B' and prefix ~= '\239\187' then return end
    if prefix ~= '\255\254' then file:seek('set', 0) end
    local next_line = wide and wide_line or function(f) return f:read('*l') end
    local header = next_line(file)
    if not header or not header:gsub('^\239\187\191', ''):match('^%[Bookmark%]%s*$') then return end
    local entries, seen = {}, {}
    for line in next_line, file do
        if line:match('^%s*%[') then break end
        local stamp, title = line:match('^%s*%d+%s*=%s*(%d+)%*([^*\r\n]*)')
        local ms = tonumber(stamp)
        if ms and ms < math.huge and not seen[ms] then
            entries[#entries + 1] = {time = ms / 1000, title = title}
            seen[ms] = true
        end
    end
    if #entries == 0 then return end
    table.sort(entries, function(a, b) return a.time < b.time end)
    return entries
end

mp.add_hook('on_load', 50, function()
    pending = nil
    if not mp.get_property_bool('options/autoload-files', true)
        or mp.get_property('options/chapters-file', '') ~= '' then return end

    local path = mp.get_property('path', '')
    if path == '-' or path:find('://', 1, true) then return end
    local stem = path:match('^(.*)%.[^./\\]+$')
    if not stem then return end

    local pbf = open_sidecar(stem .. '.pbf')
    if pbf then
        pending = read_bookmarks(pbf)
        pbf:close()
        if pending then return end
    end
    for _, suffix in ipairs({'.chapters.ffmetadata', '.ffmetadata'}) do
        local candidate = stem .. suffix
        local file = open_sidecar(candidate)
        if file then
            local header = file:read(12)
            file:close()
            if header == ';FFMETADATA1' then
                mp.set_property('file-local-options/chapters-file', candidate)
                return
            end
        end
    end
end)

-- Wait for the demuxer to populate the embedded chapter list before replacing it.
mp.add_hook('on_preloaded', 50, function()
    local entries = pending
    pending = nil
    if entries and mp.get_property('options/chapters-file', '') == '' then
        mp.set_property_native('chapter-list', entries)
    end
end)
