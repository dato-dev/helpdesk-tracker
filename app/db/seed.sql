INSERT INTO roles(name) VALUES ('admin'),('agent'),('user')
ON CONFLICT DO NOTHING;

INSERT INTO ticket_statuses(id, code, name) VALUES
 (1,'new','Новый'),
 (2,'in_progress','В работе'),
 (3,'pending','Ожидает ответа'),
 (4,'resolved','Решён'),
 (5,'closed','Закрыт')
ON CONFLICT DO NOTHING;

INSERT INTO priorities(id, code, weight) VALUES
 (1,'low',10),(2,'medium',50),(3,'high',80),(4,'critical',100)
ON CONFLICT DO NOTHING;

INSERT INTO categories(id, name) VALUES
 (1,'Инцидент'),(2,'Запрос'),(3,'Доступ'),(4,'Оборудование')
ON CONFLICT DO NOTHING;

INSERT INTO sla_policies(id, name, first_response_mins, resolution_mins) VALUES
 (1,'Стандарт',60,1440),(2,'Высокий',30,720),(3,'Критичный',15,240)
ON CONFLICT DO NOTHING;
