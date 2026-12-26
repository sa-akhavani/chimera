FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
COPY java-spring/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY java-spring/src ./src
COPY java-spring/application.properties ./src/main/resources/application.properties
RUN mvn -q -B package -DskipTests

FROM eclipse-temurin:21-jre
WORKDIR /app
COPY --from=build /src/target/java-spring-0.1.0.jar app.jar
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "app.jar"]
