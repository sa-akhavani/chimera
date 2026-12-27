FROM php:8.4-cli
WORKDIR /app
COPY php-native/index.php .
COPY php-native/php.ini /usr/local/etc/php/conf.d/chimera.ini
ENV PORT=8080
EXPOSE 8080
# The built-in server routes every path to index.php, so method and path
# interchangeability both reach the parser. PORT is honoured so the fleet also
# runs under host networking, where witnesses cannot all bind 8080.
CMD ["sh", "-c", "php -S 0.0.0.0:${PORT} index.php"]
