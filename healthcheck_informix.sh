#!/bin/bash
# Проверяем, что Informix отвечает на SQL-запрос
echo "SELECT 1 FROM systables WHERE tabid=1;" | dbaccess sysmaster - 2>/dev/null | grep -q "1