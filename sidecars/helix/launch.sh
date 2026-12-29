#!/bin/sh
exec "${0%/*}/../Resources/runtime/${0##*/}" "$@"
