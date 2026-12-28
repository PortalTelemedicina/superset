/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import { t } from '@apache-superset/core/translation';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { FormModal, Input, FormItem } from '@superset-ui/core/components';
import { UserObject } from 'src/pages/UsersList/types';
import { BaseUserListModalProps, FormValues } from './types';
import { resetUserPassword } from './utils';

export interface ResetPasswordModalProps extends BaseUserListModalProps {
  user: UserObject;
}

export default function ResetPasswordModal({
  show,
  onHide,
  onSave,
  user,
}: ResetPasswordModalProps) {
  const { addDangerToast, addSuccessToast } = useToasts();

  const handleFormSubmit = async (values: FormValues) => {
    try {
      await resetUserPassword(user.id, values.password as string);
      addSuccessToast(t('The password has been reset successfully.'));
    } catch (err) {
      addDangerToast(
        t('There was an error resetting the password. Please, try again.'),
      );
      throw err;
    }
  };

  return (
    <FormModal
      show={show}
      onHide={onHide}
      name="Reset Password"
      title={t('Reset password of %s', user.username)}
      onSave={onSave}
      formSubmitHandler={handleFormSubmit}
      requiredFields={['password', 'confirmPassword']}
    >
      <>
        <FormItem
          name="password"
          label={t('New password')}
          rules={[{ required: true, message: t('Password is required') }]}
        >
          <Input.Password
            name="password"
            autoComplete="new-password"
            placeholder={t("Enter the user's new password")}
          />
        </FormItem>
        <FormItem
          name="confirmPassword"
          label={t('Confirm Password')}
          dependencies={['password']}
          rules={[
            { required: true, message: t('Please confirm your password') },
            ({ getFieldValue }) => ({
              validator(_, value) {
                if (!value || getFieldValue('password') === value) {
                  return Promise.resolve();
                }
                return Promise.reject(new Error(t('Passwords do not match!')));
              },
            }),
          ]}
        >
          <Input.Password
            name="confirmPassword"
            autoComplete="new-password"
            placeholder={t("Confirm the user's password")}
          />
        </FormItem>
      </>
    </FormModal>
  );
}
